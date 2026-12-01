"""Sequential GGUF/llama.cpp model benchmark. No Git, source archives or third-party packages."""
import argparse
import contextlib
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

sys.dont_write_bytecode = True
from run_e0 import check_unreal_closed, pick
from atomic_files import replace_with_retry

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class BatchStop(Exception):
    pass


class ModelProblem(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def utc():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    replace_with_retry(temporary, path)


def inside(root, relative):
    value = (root / relative).resolve()
    if not value.is_relative_to(root.resolve()) or value == root.resolve():
        raise ValueError("Path must remain inside project: " + str(relative))
    return value


def sha256(path, cancelled=lambda: None):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(8 * 1024 * 1024):
            cancelled()
            digest.update(chunk)
    return digest.hexdigest()


def assert_port_free(port):
    with socket.socket() as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as error:
            raise ModelProblem("PortBusy", f"127.0.0.1:{port} is occupied; existing processes are left running") from error


@contextlib.contextmanager
def batch_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".batch.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name != "nt":
            raise RuntimeError("This launcher currently supports Windows only")
        import msvcrt
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ModelProblem("BatchAlreadyRunning", "Another batch owns this project") from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def terminate_owned(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def prepare_runtime(root, registry, server_override=None):
    plan = registry["runtimePlan"]
    executable = pathlib.Path(server_override).resolve() if server_override else inside(root, plan["targetExecutable"])
    if executable.is_file():
        return executable
    if server_override:
        raise ModelProblem("MissingRuntime", str(executable))
    candidate = pathlib.Path(plan.get("candidateExecutable", ""))
    if not candidate.is_file():
        raise ModelProblem("MissingRuntime", str(executable))
    if executable.parent.exists():
        raise ModelProblem("IncompleteRuntime", f"Runtime directory exists without executable: {executable.parent}")
    stage = executable.parent.with_name(executable.parent.name + ".staging-" + uuid.uuid4().hex[:10])
    stage.mkdir(parents=True, exist_ok=False)
    inventory = []
    for source in [candidate, *candidate.parent.glob("*.dll")]:
        destination = stage / (executable.name if source == candidate else source.name)
        shutil.copy2(source, destination)
        expected = sha256(source)
        if sha256(destination) != expected:
            raise ModelProblem("RuntimeCopyMismatch", str(source))
        inventory.append(dict(name=destination.name, sha256=expected, source=str(source)))
    save_json(stage / "runtime_inventory.json", dict(copied_utc=utc(), files=inventory))
    stage.rename(executable.parent)
    print(f"Runtime prepared: {executable}", flush=True)
    return executable


def validate_registry(root, registry, requested):
    models = [m for m in registry["models"] if m.get("enabled", True)]
    ids = [m["id"] for m in models]
    if len(ids) != len(set(ids)):
        raise ValueError("Model IDs must be unique")
    if requested:
        unknown = set(requested) - set(ids)
        if unknown:
            raise ValueError("Unknown/disabled models: " + ", ".join(sorted(unknown)))
        models = [m for m in models if m["id"] in requested]
    if not models:
        raise ValueError("No enabled models selected")
    for model in models:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", model["id"]):
            raise ValueError("Model ID must use ASCII letters, digits, dot, dash or underscore")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", model["sha256"]) or model["sizeBytes"] <= 0:
            raise ValueError("Each model needs a SHA-256 and positive file size")
        if inside(root, model["relativePath"]).suffix.lower() != ".gguf":
            raise ValueError("Only llama.cpp GGUF models are supported by this runner")
        config = inside(root, model["benchmarkConfig"])
        if not config.is_file():
            raise ValueError("Missing model benchmark config: " + str(config))
    policy = registry["experimentPolicy"]
    for field in ("mainLogicalRequestsPerModel", "warmupRequests", "speedProbeRequests"):
        if not isinstance(policy[field], int) or policy[field] < 1:
            raise ValueError("Invalid experiment policy: " + field)
    if not math.isfinite(policy["minimumServerTPS"]) or policy["minimumServerTPS"] <= 0:
        raise ValueError("Invalid minimumServerTPS")
    return models


def ensure_model(root, model, download, cancelled, fixture=False):
    path = inside(root, model["relativePath"])
    size, expected = model["sizeBytes"], model["sha256"].lower()
    if not path.exists() and download:
        url = model.get("downloadURL", "")
        parsed = urllib.parse.urlsplit(url)
        allowed_fixture = fixture and parsed.hostname in ("localhost", "127.0.0.1")
        if parsed.scheme != "https" and not allowed_fixture:
            raise ModelProblem("DownloadURLMissing", "A fixed HTTPS downloadURL is required")
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + "." + expected[:12] + ".part")
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > size:
            raise ModelProblem("DownloadSizeMismatch", str(partial))
        if shutil.disk_usage(path.parent).free < size - offset + 1024**3:
            raise ModelProblem("InsufficientDiskSpace", f"Need {size - offset} bytes plus 1 GiB margin")
        if offset < size:
            headers = {"Range": f"bytes={offset}-"} if offset else {}
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                if offset and response.status == 206:
                    if not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                        raise ModelProblem("InvalidDownloadRange", "Server returned unexpected range")
                elif response.status == 200:
                    offset = 0
                else:
                    raise ModelProblem("DownloadHTTPError", str(response.status))
                last_print = 0.0
                with partial.open("ab" if offset else "wb") as stream:
                    while chunk := response.read(4 * 1024 * 1024):
                        cancelled()
                        if offset + len(chunk) > size:
                            raise ModelProblem("DownloadSizeMismatch", "Response exceeds pinned file size")
                        stream.write(chunk)
                        offset += len(chunk)
                        if time.monotonic() - last_print > 15:
                            print(f"Download {model['id']}: {offset / size:.1%}", flush=True)
                            last_print = time.monotonic()
        check_model_file(partial, size)
        if path.exists():
            raise ModelProblem("ModelAppearedDuringDownload", "Existing destination will not be overwritten")
        partial.rename(path)
    check_model_file(path, size)
    return path, None


def check_model_file(path, size):
    if not path.is_file():
        raise ModelProblem("MissingModel", str(path))
    if path.stat().st_size != size:
        raise ModelProblem("ModelSizeMismatch", str(path))
    with path.open("rb") as stream:
        if stream.read(4) != b"GGUF":
            raise ModelProblem("InvalidGGUF", str(path))


def runtime_arguments(registry, model, model_path, port, working_directory=None):
    args = list(registry["runtimePlan"].get("commonArguments", [])) + list(model.get("extraServerArguments", []))
    # Host/port/model/alias are controlled by the batch; preserve other explicit options.
    controlled = {"--host", "--port", "--model", "-m", "--alias", "-a"}
    filtered, index = [], 0
    while index < len(args):
        token = str(args[index])
        if token.split("=", 1)[0] in controlled:
            index += 1 if "=" in token else 2
        else:
            filtered.append(token)
            index += 1
    # This Windows llama.cpp build converts non-ASCII argv paths incorrectly.
    # Windows sets cwd as Unicode; an ASCII model path relative to cwd avoids
    # passing the package's Korean directory name through the narrow argv path.
    model_argument = os.path.relpath(model_path, working_directory) if working_directory else str(model_path)
    return ["-m", model_argument, "--alias", model["id"], "--host", "127.0.0.1", "--port", str(port), *filtered]


def load_ready(process, base_url, model_id, timeout, cancelled):
    deadline = time.monotonic() + timeout
    last_error = "not ready"
    while time.monotonic() < deadline:
        cancelled()
        if process.poll() is not None:
            raise ModelProblem("ModelLoadFailed", f"llama-server exited with code {process.returncode}; see server logs")
        try:
            def get(path):
                with urllib.request.urlopen(base_url + path, timeout=2) as response:
                    return json.load(response)
            health, models, slots = get("/health"), get("/v1/models"), get("/slots")
            identity = any(m.get("id") == model_id for m in models.get("data", []))
            idle = isinstance(slots, list) and slots and all(s.get("is_processing") is False for s in slots)
            if health.get("status") == "ok" and identity and idle:
                return
            last_error = "Health, model alias or idle-slot verification did not match"
        except (OSError, ValueError, AttributeError, TypeError) as error:
            last_error = str(error)
        time.sleep(.25)
    raise ModelProblem("ModelLoadTimeout", last_error)


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def summarize_run(root, condition_id, model_id, expected):
    matches = []
    for folder in (root / "Saved/BenchmarkResults").glob("*"):
        try:
            manifest = read_json(folder / "manifest.json")
            settings = manifest["settings"]
            if pick(settings, "conditionID") == condition_id and pick(settings, "modelID") == model_id:
                matches.append(folder)
        except (OSError, ValueError, KeyError):
            continue
    if len(matches) != 1:
        raise ModelProblem("BenchmarkResultMissing", f"Expected one matching run, found {len(matches)}")
    folder = matches[0]
    requests, events = rows(folder / "requests.jsonl"), rows(folder / "events.jsonl")
    main = [r for r in requests if not r.get("is_warmup") and not r.get("is_speed_probe")]
    eligibility = read_json(folder / "eligibility.json") if (folder / "eligibility.json").exists() else None
    report = dict(result_directory=str(folder), main_requests=len(main),
                  main_succeeded=sum(r["status"] == "Succeeded" for r in main),
                  warmup_requests=sum(bool(r.get("is_warmup")) for r in requests),
                  speed_probe_requests=sum(bool(r.get("is_speed_probe")) for r in requests),
                  skipped_requests=len(rows(folder / "skipped_requests.jsonl")), eligibility=eligibility)
    finished = [e.get("detail", "") for e in events if e.get("event") == "RunFinished"]
    if any("Cancelled" in text for text in finished):
        report["status"] = "Cancelled"
    elif not finished:
        report["status"] = "BenchmarkInterrupted"
    elif eligibility and eligibility["status"] in ("SkippedLowTPS", "PreflightMetricsUnavailable", "PreflightFailed"):
        report["status"] = eligibility["status"] if not main and report["skipped_requests"] == expected else "IncompleteResults"
    elif eligibility and eligibility["status"] == "Passed" and len(main) == expected and "Completed" in finished[-1]:
        report["status"] = "Completed" if all(r["status"] == "Succeeded" for r in main) else "CompletedWithFailures"
    else:
        report["status"] = "IncompleteResults"
    return report


def update_summary(directory, report):
    report["updated_utc"] = utc()
    save_json(directory / "summary.json", report)
    lines = ["# 전체 모델 벤치마크", "", f"상태: {report['status']}",
             f"검증용 실행: {report['development_run']}; 가상 모델 검증: {report['test_fixture']}", "",
             "| 모델 | 상태 | 본 요청 | 생략 | 판정 TPS 중앙값 |", "|---|---|---:|---:|---:|"]
    for model in report["models"]:
        median = (model.get("eligibility") or {}).get("median_tps")
        label = str(model["label"]).replace("|", "/").replace("\n", " ")
        lines.append(f"| {label} | {model['status']} | {model.get('main_requests', 0)} | {model.get('skipped_requests', 0)} | {median if median is not None else '미측정'} |")
    lines += ["", "세부 사유·실행 인자·로그·결과 경로는 summary.json과 모델별 폴더에 기록한다.",
              "미전송 요청과 워밍업·속도 판정 요청은 본 측정 성공률에서 제외한다."]
    (directory / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_model(args, root, registry, model, executable, version, directory, batch_id, entry, cancelled):
    model_path, digest = ensure_model(root, model, args.download_missing, cancelled, registry.get("testFixture", False))
    entry.update(model_file=str(model_path), model_sha256=digest,
                 model_file_check="SizeAndGGUFHeaderOnly", status="Loading")
    assert_port_free(args.port)
    server_args = runtime_arguments(registry, model, model_path, args.port, root)
    prefix = registry["runtimePlan"].get("launchPrefixArguments", [])
    command = [str(executable), *prefix, *server_args]
    entry["server_command"] = command
    entry["runtime_version"] = version
    server, engine, resources, resource_log = None, None, None, None
    base_url = f"http://127.0.0.1:{args.port}"
    try:
        with (directory / "server.stdout.log").open("wb") as stdout, (directory / "server.stderr.log").open("wb") as stderr:
            server = subprocess.Popen(command, cwd=str(root), stdout=stdout, stderr=stderr, creationflags=HIDDEN)
            entry["server_pid"] = server.pid
            load_ready(server, base_url, model["id"], args.load_timeout, cancelled)
            entry["model_alias_verified"] = True
            entry["status"] = "Benchmarking"
            cancelled()
            config = read_json(inside(root, model["benchmarkConfig"]))
            policy = registry["experimentPolicy"]
            condition_id = f"{pick(config, 'environmentID', 'E1')}_{batch_id}_{model['id']}"
            overrides = dict(bUseMock=False, bDevelopmentRun=not args.measured, bStream=True, modelID=model["id"],
                          modelFile=str(model_path), runtimeVersion=version, serverArguments=subprocess.list2cmdline(server_args),
                          conditionID=condition_id, endpoint=base_url + "/v1/chat/completions",
                          healthURL=base_url + "/health", slotsURL=base_url + "/slots",
                          totalRequestCount=policy["mainLogicalRequestsPerModel"], warmupRequestCount=policy["warmupRequests"],
                          bEnableSpeedGate=True, speedProbeCount=policy["speedProbeRequests"], minTokensPerSecond=policy["minimumServerTPS"])
            changed_keys = {key.lower() for key in overrides}
            config = {key: value for key, value in config.items() if key.lower() not in changed_keys}
            config.update(overrides)
            config_path = directory / "benchmark.json"
            save_json(config_path, config)
            engine_exe = pathlib.Path(args.engine_root) / "Engine/Binaries/Win64/UnrealEditor.exe"
            engine_args = [str(engine_exe), str(root / "Benchmark.uproject"), "/Engine/Maps/Entry", "-game", "-windowed",
                           "-ResX=1280", "-ResY=720", "-nop4", "-nosplash", "-BenchmarkAutoRun", "-BenchmarkQuit",
                           f"-BenchmarkConfig={config_path}", f"-BenchmarkActors={args.actors}", f"-abslog={directory / 'engine.log'}"]
            if args.verification_headless:
                engine_args += ["-nullrhi", "-nosound", "-unattended", "-BenchmarkHeadless"]
            entry["engine_command"] = engine_args
            with (directory / "engine.console.log").open("wb") as engine_output:
                engine = subprocess.Popen(engine_args, cwd=str(root), stdout=engine_output, stderr=subprocess.STDOUT, creationflags=HIDDEN)
                entry["engine_pid"] = engine.pid
                # Outer watchdog respects configured per-request and idle budgets.
                task_count = sum(policy[key] for key in ("mainLogicalRequestsPerModel", "warmupRequests", "speedProbeRequests"))
                budget = args.benchmark_timeout or (task_count * (config.get("requestTimeoutSeconds", 90) + config.get("idleTimeoutSeconds", 30) + config.get("cooldownSeconds", 1) + config.get("uiAcknowledgementTimeoutSeconds", 5)) + 120)
                deadline = time.monotonic() + budget
                resource_log = (directory / "resources.log").open("wb")
                resource_command = [sys.executable, str(root / "Tools/collect_resources.py"),
                                    "--pid", str(server.pid), "--pid", str(engine.pid),
                                    "--seconds", str(budget + 30), "--interval", "0.5",
                                    "--output", str(directory / "resources.jsonl"),
                                    "--stop-file", str(directory / "resources.stop")]
                resources = subprocess.Popen(resource_command, stdout=resource_log, stderr=subprocess.STDOUT, creationflags=HIDDEN)
                entry.update(resources_file=str(directory / "resources.jsonl"), resources_pid=resources.pid,
                             gpu_memory_scope="whole_device", resource_collection_status="Running")
                while engine.poll() is None:
                    cancelled()
                    if server.poll() is not None:
                        raise ModelProblem("ServerExitedDuringBenchmark", "Server stopped while Unreal was running")
                    if time.monotonic() > deadline:
                        raise ModelProblem("BenchmarkTimeout", "Outer benchmark watchdog expired")
                    time.sleep(.25)
            entry["engine_exit_code"] = engine.returncode
            try:
                entry.update(summarize_run(root, condition_id, model["id"], policy["mainLogicalRequestsPerModel"]))
            except ModelProblem as error:
                entry.update(status=error.status, detail=str(error))
                raise BatchStop("Unreal exited without a result; remaining models will not start") from error
            if entry["status"] in ("Cancelled", "BenchmarkInterrupted", "BenchmarkResultMissing"):
                raise BatchStop("Unreal run stopped; remaining models will not start")
    finally:
        if resources is not None:
            (directory / "resources.stop").write_text("Stop sampling after benchmark", encoding="utf-8")
            try:
                resources.wait(timeout=5)
                entry["resource_collection_status"] = "Completed" if resources.returncode == 0 and (directory / "resources.jsonl").is_file() and (directory / "resources.jsonl").stat().st_size > 0 else "Failed"
            except subprocess.TimeoutExpired:
                terminate_owned(resources)
                entry["resource_collection_status"] = "ForcedStop"
        if resource_log is not None:
            resource_log.close()
        terminate_owned(engine)
        terminate_owned(server)
        entry["owned_processes_stopped"] = True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    parser.add_argument("--registry", type=pathlib.Path)
    parser.add_argument("--model", action="append", dest="models")
    parser.add_argument("--engine-root", default=r"C:\Program Files\Epic Games\UE_5.7")
    parser.add_argument("--server-exe")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--actors", type=int, default=0)
    parser.add_argument("--load-timeout", type=float, default=300)
    parser.add_argument("--benchmark-timeout", type=float, default=0)
    parser.add_argument("--download-missing", action="store_true")
    parser.add_argument("--measured", action="store_true")
    parser.add_argument("--check", action="store_true", help="Read-only prerequisite check; no processes, copying or downloading")
    parser.add_argument("--prepare-runtime-only", action="store_true")
    parser.add_argument("--verification-headless", action="store_true", help="NullRHI verification only; cannot be measured")
    args = parser.parse_args(argv)
    root = args.project_root.resolve()
    if not 1 <= args.port <= 65535 or not 0 <= args.actors <= 10000 or not math.isfinite(args.load_timeout) or not math.isfinite(args.benchmark_timeout) or args.load_timeout <= 0 or args.benchmark_timeout < 0:
        parser.error("Invalid port, actor count or timeout")
    if not (root / "Benchmark.uproject").is_file():
        parser.error("Benchmark.uproject missing from project root")
    registry = read_json(args.registry or root / "Config/BenchmarkModels.json")
    fixture = registry.get("testFixture", False)
    if not fixture and registry["experimentPolicy"].get("conditionCount", 1) > 1 and not args.check and not args.prepare_runtime_only:
        parser.error("Use run_matrix.py or RunAllModels.ps1: current policy is 16 conditions and 1600 main requests per model")
    if args.measured and (args.verification_headless or fixture):
        parser.error("Verification/fixture runs cannot be marked measured")
    models = validate_registry(root, registry, args.models)
    if args.check:
        executable = pathlib.Path(args.server_exe) if args.server_exe else inside(root, registry["runtimePlan"]["targetExecutable"])
        state = dict(runtime_ready=executable.is_file(), runtime=str(executable), models=[])
        for model in models:
            try:
                path, digest = ensure_model(root, model, False, lambda: None)
                state["models"].append(dict(id=model["id"], status="Ready", path=str(path),
                                            sha256=digest, model_file_check="SizeAndGGUFHeaderOnly"))
            except ModelProblem as error:
                state["models"].append(dict(id=model["id"], status=error.status, detail=str(error)))
        print(json.dumps(state, ensure_ascii=False, indent=2), flush=True)
        return 0 if state["runtime_ready"] and all(m["status"] == "Ready" for m in state["models"]) else 2
    batch_root = root / "Saved/BenchmarkBatches"
    with batch_lock(batch_root):
        executable = prepare_runtime(root, registry, args.server_exe)
        if args.prepare_runtime_only:
            return 0
        check_unreal_closed()
        assert_port_free(args.port)
        engine_exe = pathlib.Path(args.engine_root) / "Engine/Binaries/Win64/UnrealEditor.exe"
        if not engine_exe.is_file():
            raise ModelProblem("MissingUnrealEngine", str(engine_exe))
        version_command = [str(executable), *registry["runtimePlan"].get("launchPrefixArguments", []), "--version"]
        version_result = subprocess.run(version_command, capture_output=True, text=True, errors="replace", timeout=30, creationflags=HIDDEN, check=True)
        version = (version_result.stdout + version_result.stderr).strip()
        batch_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:12]
        directory = batch_root / batch_id
        directory.mkdir(exist_ok=False)
        save_json(directory / "registry.json", registry)
        report = dict(batch_id=batch_id, started_utc=utc(), status="Running", development_run=not args.measured,
                      test_fixture=fixture, runtime=str(executable), runtime_version=version,
                      runtime_executable_sha256=sha256(executable), policy=registry["experimentPolicy"],
                      models=[dict(id=m["id"], label=m.get("label", m["id"]), status="Pending") for m in models])
        report["runtime_files"] = [dict(name=p.name, size_bytes=p.stat().st_size, sha256=sha256(p))
                                   for p in [executable, *executable.parent.glob("*.dll")]]
        update_summary(directory, report)
        print(f"BATCH_DIRECTORY={directory}", flush=True)
        print("Stop all models: Ctrl+C, the UE Stop button, or create a file named STOP in the batch directory.", flush=True)

        last_summary_at = 0.0
        def cancelled():
            nonlocal last_summary_at
            if (directory / "STOP").exists():
                raise BatchStop("STOP file requested")
            if time.monotonic() - last_summary_at > 5:
                update_summary(directory, report)
                last_summary_at = time.monotonic()

        try:
            for index, (model, entry) in enumerate(zip(models, report["models"]), 1):
                cancelled()
                check_unreal_closed()
                assert_port_free(args.port)
                model_directory = directory / f"{index:02d}_{model['id']}"
                model_directory.mkdir(exist_ok=False)
                entry.update(started_utc=utc(), logs=str(model_directory), status="Preparing")
                update_summary(directory, report)
                print(f"[{index}/{len(models)}] {entry['label']}", flush=True)
                try:
                    run_model(args, root, registry, model, executable, version, model_directory, batch_id, entry, cancelled)
                except ModelProblem as error:
                    entry.update(status=error.status, detail=str(error))
                    if error.status == "PortBusy":
                        raise
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    entry.update(status="ModelExecutionError", detail=str(error))
                finally:
                    entry["ended_utc"] = utc()
                    update_summary(directory, report)
                print(f"  -> {entry['status']}", flush=True)
            report["status"] = "Finished"
        except (KeyboardInterrupt, BatchStop) as error:
            report.update(status="Cancelled", detail=str(error) or "KeyboardInterrupt")
            for entry in report["models"]:
                if entry["status"] == "Pending":
                    entry["status"] = "NotRunBatchCancelled"
                elif entry["status"] in ("Preparing", "Loading", "Benchmarking"):
                    entry["status"] = "Cancelled"
        except BaseException as error:
            report.update(status="Aborted", detail=str(error))
            for entry in report["models"]:
                if entry["status"] == "Pending":
                    entry["status"] = "NotRunBatchAborted"
            raise
        finally:
            report["ended_utc"] = utc()
            update_summary(directory, report)
            print(f"BATCH_SUMMARY={directory / 'summary.json'}", flush=True)
        return 0 if report["status"] == "Finished" and all(m["status"] in ("Completed", "SkippedLowTPS") for m in report["models"]) else 2


if __name__ == "__main__":
    try:
        sys_exit = main()
    except (ModelProblem, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"ERROR {getattr(error, 'status', type(error).__name__)}: {error}", flush=True)
        sys_exit = 2
    raise SystemExit(sys_exit)
