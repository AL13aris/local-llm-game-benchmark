"""Exercise real sequential server/UE process orchestration with synthetic model fixtures."""
import hashlib
import json
import pathlib
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import run_all_models as batch

ROOT = pathlib.Path(__file__).resolve().parents[1]
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def port_number():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    batch.check_unreal_closed()
    test = ROOT / "Saved/Validation" / ("BatchFixture_" + uuid.uuid4().hex[:8])
    test.mkdir(parents=True)
    source = batch.read_json(ROOT / "Config/BenchmarkModels.json")
    registry = dict(source, testFixture=True, models=[])
    registry['experimentPolicy'] = dict(source['experimentPolicy'], mainLogicalRequestsPerModel=100)
    registry["runtimePlan"] = dict(source["runtimePlan"], launchPrefixArguments=[str(ROOT / "Tools/fixture_batch_server.py")])
    outcomes = [
        ("missing", "normal", "MissingModel"), ("corrupt", "normal", "ModelHashMismatch"),
        ("loading", "load_failure", "ModelLoadFailed"), ("slow", "slow_gate", "SkippedLowTPS"),
        ("fast", "cold_then_fast", "Completed"), ("timing", "missing_gate", "PreflightMetricsUnavailable"),
    ]
    for name, mode, expected in outcomes:
        payload = b"GGUF" + json.dumps(dict(mode=mode)).encode()
        model_file = test / (name + ".gguf")
        if name != "missing":
            model_file.write_bytes(payload if name != "corrupt" else payload[:-1] + b"!")
        config = batch.read_json(ROOT / "Config/BenchmarkExample.json")
        config.update(cooldownSeconds=0, attemptTimeoutSeconds=3, requestTimeoutSeconds=10, idleTimeoutSeconds=10)
        config_file = test / (name + ".json")
        batch.save_json(config_file, config)
        registry["models"].append(dict(id="TEST_" + name, label="TEST_FIXTURE " + name, sizeBytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(), relativePath=model_file.relative_to(ROOT).as_posix(),
            benchmarkConfig=config_file.relative_to(ROOT).as_posix(), quantization="SYNTHETIC_NOT_A_MODEL"))
    registry_file = test / "registry.json"
    batch.save_json(registry_file, registry)
    port = port_number()
    command = [sys.executable, str(ROOT / "Tools/run_all_models.py"), "--registry", str(registry_file),
               "--server-exe", sys.executable, "--verification-headless", "--port", str(port),
               "--load-timeout", "5", "--benchmark-timeout", "60"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=140, creationflags=FLAGS)
    (test / "batch.console.log").write_text(result.stdout + result.stderr, encoding="utf-8")
    assert result.returncode == 2, result.stdout + result.stderr
    summary_path = pathlib.Path(next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("BATCH_SUMMARY=")))
    report = batch.read_json(summary_path)
    assert report["status"] == "Finished" and report["test_fixture"] and report["development_run"]
    for model, (_, _, expected) in zip(report["models"], outcomes):
        assert model["status"] == expected, model
        if expected == "Completed":
            assert model["main_requests"] == 100 and model["main_succeeded"] == 100
            assert model["warmup_requests"] == 3 and model["speed_probe_requests"] == 3
            assert model["resource_collection_status"] == "Completed"
            samples = batch.rows(pathlib.Path(model["resources_file"]))
            assert samples and samples[0]["gpu_scope"] == "whole_device"
            assert {p["pid"] for p in samples[0]["processes"]} == {model["server_pid"], model["engine_pid"]}
        if expected in ("SkippedLowTPS", "PreflightMetricsUnavailable"):
            assert model["skipped_requests"] == 100 and model["main_requests"] == 0
        if "server_pid" in model:
            assert model["owned_processes_stopped"]
    batch.assert_port_free(port)
    print("Sequential batch, continuation after load/metric failures, and 100-request run: passed", flush=True)

    # Never kill an unrelated process holding the configured port.
    external = subprocess.Popen([sys.executable, str(ROOT / "Tools/fixture_batch_server.py"), "-m", str(test / "fast.gguf"),
                                 "--alias", "TEST_existing", "--port", str(port)], stdout=subprocess.DEVNULL, creationflags=FLAGS)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=.2).close()
                break
            except OSError:
                time.sleep(.05)
        occupied = subprocess.run(command, capture_output=True, text=True, timeout=15, creationflags=FLAGS)
        assert occupied.returncode == 2 and "PortBusy" in occupied.stdout
        assert external.poll() is None
        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).close()
    finally:
        batch.terminate_owned(external)
    print("Existing server preserved on port collision: passed", flush=True)

    # Stop while a batch-owned UE/server pair is active; later model must remain unstarted.
    stopped_registry = dict(registry, models=[registry["models"][4], registry["models"][3]])
    config_file = ROOT / stopped_registry["models"][0]["benchmarkConfig"]
    config = batch.read_json(config_file)
    config["cooldownSeconds"] = .2
    batch.save_json(config_file, config)
    stop_registry_file = test / "stop_registry.json"
    batch.save_json(stop_registry_file, stopped_registry)
    stop_command = list(command)
    stop_command[stop_command.index("--registry") + 1] = str(stop_registry_file)
    batches = ROOT / "Saved/BenchmarkBatches"
    previous = set(p for p in batches.iterdir() if p.is_dir())
    with (test / "stop.console.log").open("w", encoding="utf-8") as output:
        process = subprocess.Popen(stop_command, stdout=output, stderr=subprocess.STDOUT, creationflags=FLAGS)
        try:
            deadline = time.monotonic() + 30
            directory = None
            while time.monotonic() < deadline:
                created = set(p for p in batches.iterdir() if p.is_dir()) - previous
                if created:
                    directory = created.pop()
                    if list(directory.glob("*/engine.console.log")):
                        (directory / "STOP").write_text("test cancellation", encoding="utf-8")
                        break
                assert process.poll() is None, "Batch ended before cancellation"
                time.sleep(.1)
            assert directory is not None
            assert process.wait(timeout=20) == 2
        finally:
            batch.terminate_owned(process)
    stopped = batch.read_json(directory / "summary.json")
    assert stopped["status"] == "Cancelled"
    assert stopped["models"][0]["status"] == "Cancelled"
    assert stopped["models"][1]["status"] == "NotRunBatchCancelled"
    assert stopped["models"][0]["owned_processes_stopped"]
    batch.assert_port_free(port)
    batch.check_unreal_closed()
    print("Stop prevents subsequent model startup and cleans owned processes: passed", flush=True)

    # Small local transfer checks the same pinned-hash download/partial-resume path.
    payload = b"GGUF" + bytes(range(256)) * 100
    class DownloadHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            offset = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
            self.send_response(206 if offset else 200)
            self.send_header("Content-Length", str(len(payload) - offset))
            if offset:
                self.send_header("Content-Range", f"bytes {offset}-{len(payload)-1}/{len(payload)}")
            self.end_headers()
            self.wfile.write(payload[offset:])
    transfer = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
    thread = threading.Thread(target=transfer.serve_forever, daemon=True)
    thread.start()
    try:
        download_path = test / "download.gguf"
        expected = hashlib.sha256(payload).hexdigest()
        download_path.with_name(download_path.name + "." + expected[:12] + ".part").write_bytes(payload[:1000])
        model = dict(id="TEST_download", relativePath=download_path.relative_to(ROOT).as_posix(), sizeBytes=len(payload),
                     sha256=expected, downloadURL=f"http://127.0.0.1:{transfer.server_port}/model")
        path, digest = batch.ensure_model(ROOT, model, True, lambda: None, fixture=True)
        assert path.read_bytes() == payload and digest == expected
        # Corrupt files must never be silently overwritten or replaced from the network.
        path.write_bytes(payload[:-1] + b"!")
        try:
            batch.ensure_model(ROOT, model, True, lambda: None, fixture=True)
        except batch.ModelProblem as error:
            assert error.status == "ModelHashMismatch"
        else:
            raise AssertionError("Corrupted existing model was accepted")
    finally:
        transfer.shutdown()
        transfer.server_close()
    final = dict(sequential_batch_passed=True, fixture_models=len(outcomes), batch_summary=str(summary_path),
                 port_ownership_passed=True, cancellation_passed=True, partial_download_integrity_passed=True,
                 real_model_tested=False, validation_directory=str(test))
    batch.save_json(ROOT / "Saved/Validation/model_batch_results.json", final)
    print(json.dumps(final), flush=True)


if __name__ == "__main__":
    main()
