"""Separate Basalt E0 exploration. Reuses the original request timer and task export.

python Tools/run_basalt_e0.py --mode smoke
python Tools/run_basalt_e0.py --mode measured
python Tools/run_basalt_e0.py --summarize PATH_TO_RUN
"""
import argparse
import copy
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone

import run_condition as common
from dialogue_judge_csv import BLIND, JUDGE, FINAL_CSV, read_research, write_csv

ROOT = Path(__file__).resolve().parents[1]
PATTERN = r"^[가-힣ㄱ-ㅎㅏ-ㅣ,.!?~· ]{10,120}$"


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def append(path, value):
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(value, ensure_ascii=False) + "\n")


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def payload_for(task, model):
    original = json.loads(task["payload"])
    payload = {k: copy.deepcopy(original[k]) for k in ("messages", "temperature", "max_tokens", "seed")}
    case = task["case"]
    properties = {
        "quest_type": {"type": "string", "const": common.pick(case, "questType").lower()},
        "quest_text": {"type": "string", "pattern": PATTERN},
        "target_item_id": {"type": "string", "const": common.pick(case, "itemId")},
        "target_amount": {"type": "integer", "const": common.pick(case, "targetAmount")},
    }
    payload.update(model=model, stream=True, stream_options={"include_usage": True},
                   repetition_penalty=original["repeat_penalty"], top_p=.95, top_k=40, min_p=.05,
                   enable_thinking=False, chat_template_kwargs={"enable_thinking": False},
                   relaxed_drafting=False,
                   response_format={"type": "json_schema", "json_schema": {
                       "name": "merchant_quest", "strict": True, "schema": {
                           "type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}})
    return payload


def stream_metadata(raw):
    usage, reasoning = {}, ""
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
        if not data or data == "[DONE]":
            continue
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices", []):
            delta = choice.get("delta", {})
            reasoning += delta.get("reasoning_content") or delta.get("reasoning") or ""
    return usage, reasoning


def validate_response(result, raw, content, case):
    if result["error"]:
        raise ValueError(result["error"])
    text = common.validate(content, case, result["finish_reason"])
    if not re.fullmatch(PATTERN, text):
        raise ValueError("DialogueCharacterOrLengthConstraint")
    if set(json.loads(content)) != {"quest_type", "quest_text", "target_item_id", "target_amount"}:
        raise ValueError("UnexpectedJSONFields")
    return text


def percentile(values, p):
    if not values:
        return None
    a = sorted(values)
    i = (len(a) - 1) * p
    lo, hi = math.floor(i), math.ceil(i)
    return a[lo] + (a[hi] - a[lo]) * (i - lo)


def summarize(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rows = [r for r in read_lines(folder / "requests.jsonl") if not r["is_warmup"]]
    successes = [r for r in rows if r["llm_generation_succeeded"]]
    allowed = {r["evaluation_id"] for r in successes}
    ratings_path = folder / "researcher.csv"
    ratings = read_research(ratings_path, FINAL_CSV, allowed) if ratings_path.exists() else {}
    rated = [r for r in successes if None not in ratings.get(r["evaluation_id"], (None, None))]
    complete_quality = len(rated) == len(successes) and bool(rows)
    result = {"mode": manifest["mode"], "run_status": manifest["status"],
              "planned_measured": manifest["planned_measured"], "observed_measured": len(rows),
              "complete_run": len(rows) == manifest["planned_measured"] and manifest["status"] == "Completed",
              "successful": len(successes), "failed": len(rows) - len(successes),
              "quality_rated_requests": len(rated), "quality_pending_requests": len(successes) - len(rated),
              "success_rate": len(successes) / len(rows) if rows else None,
              "within_5s_rate": sum(r["ready_s"] <= 5 for r in successes) / len(rows) if rows else None,
              "quality_pass_rate": sum(ratings[r["evaluation_id"]] == ("O", "O") for r in rated) / len(rows) if complete_quality else None,
              "quality_and_within_5s_rate": sum(r["ready_s"] <= 5 and ratings[r["evaluation_id"]] == ("O", "O") for r in rated) / len(rows) if complete_quality else None,
              "protocol_issues": sorted({v for r in rows for v in r.get("protocol_issues", [])})}
    for key in ("ready_s", "ttft_client_s", "tps_server"):
        values = [r[key] for r in successes if isinstance(r.get(key), (float, int))]
        result[key] = {"n": len(values), "mean": statistics.mean(values) if values else None,
                       "median": statistics.median(values) if values else None, "p95": percentile(values, .95)}
    resources = read_lines(folder / "resources.jsonl")
    samples = [s for s in resources if any(r["t_0"] <= s["monotonic_s"] <= r["ended_at"] for r in rows)]
    devices = {}
    for sample in samples:
        for gpu in sample.get("gpu_devices") or []:
            devices.setdefault(gpu["uuid"], []).append(gpu["used_mib"])
    result["gpu_memory_whole_device_mib"] = {k: {"samples": len(v), "mean": statistics.mean(v), "sampled_max": max(v)} for k, v in devices.items()}
    result["resource_samples_during_measured_requests"] = len(samples)
    ram = [sum(p["working_set_bytes"] for p in s["processes"])
           for s in samples if s.get("processes") and all(p.get("working_set_bytes") is not None for p in s["processes"])]
    result["owned_process_working_set_sum_bytes"] = {"samples": len(ram), "mean": statistics.mean(ram) if ram else None,
                                                      "sampled_max": max(ram) if ram else None,
                                                      "note": "Sum of resident working sets; shared pages can be counted more than once."}
    result["interpretation"] = "Installed Basalt/model/quantization configuration, not an isolated causal runtime comparison. Failed requests remain in rate denominators; latency summaries use successful requests only. Missing metrics are null. GPU memory is whole-device sampled usage."
    save(folder / "summary.json", result)
    if rows:
        headers = ["request_id", "case_id", "status", "ready_s", "ttft_client_s", "tps_server", "attempt_count", "evaluation_id", "dialogue", "error", "protocol_issues"]
        write_csv(folder / "requests.csv", headers, ([r.get(k) for k in headers] for r in rows))
    unique = {r["evaluation_id"]: r for r in successes}
    write_csv(folder / "dialogue_to_judge.csv", BLIND, (
        (key, r["case"]["questType"], "손님에게 품목을 구해 달라는 의뢰" if r["case"]["questType"] == "Fetch" else "손님에게 품목을 팔려는 의뢰", r["case"]["itemDisplayName"], r["dialogue"])
        for key, r in unique.items()))
    # Never overwrite researcher answers when recomputing summaries.
    if not ratings_path.exists():
        write_csv(ratings_path, FINAL_CSV, ((k, "", "") for k in unique))
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return result


def get_json(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def run(args):
    common.check_unreal_closed()
    home = args.basalt_home.resolve()
    release = home / "release/basalt-v0.3.2-windows-x64"
    exe = release / "bin/basalt.exe"
    config = json.loads((home / "orca-nvfp4.json").read_text(encoding="utf-8-sig"))
    if len(config["models"]) != 1:
        raise ValueError("Expected exactly one installed model")
    model = config["models"][0]
    model_path = (home / model["model"]).resolve()
    if not exe.is_file() or not model_path.is_file():
        raise FileNotFoundError("Basalt executable or model is missing")
    # Refuse simultaneous inference, never terminate another user's server.
    processes = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in csv.reader(processes.stdout.splitlines()):
        if line and (line[0].lower().startswith("basalt") or line[0].lower() in {"llama-server.exe", "llama-cli.exe"}):
            raise RuntimeError("Close the existing inference process before E0: " + line[0])
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", args.port))
    source = ROOT / "Config/BasaltE0/cases.json"
    tasks = json.loads(source.read_text(encoding="utf-8-sig"))["tasks"]
    warmup = [t for t in tasks if t["is_warmup"] and not t.get("is_speed_probe")]
    measured = [t for t in tasks if not t["is_warmup"] and not t.get("is_speed_probe")]
    if len(warmup) != 3 or len(measured) != 100:
        raise ValueError("Expected 3 warmups and 100 measured requests")
    measured = measured[:4] if args.mode == "smoke" else measured
    folder = args.output.resolve() / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + args.mode + "_" + uuid.uuid4().hex[:6])
    (folder / "raw").mkdir(parents=True)
    model["model"] = str(model_path)
    model.update({"vision": "off", "prompt-cache": 0, "prompt-cache-every": 0,
                  "prompt-cache-root": 0, "conversation-cache-mib": 0, "conversation-cache-disk-mib": 0})
    config["server"] = {"host": "127.0.0.1", "port": args.port, "request-lines": True}
    save(folder / "basalt_config.json", config)
    shutil.copy2(source, folder / "source_cases.json")
    shutil.copy2(ROOT / "Config/BasaltE0/provenance.json", folder / "source_provenance.json")
    shutil.copy2(ROOT / "Tools/dialogue_judge_prompt.txt", folder / "dialogue_judge_prompt.txt")
    manifest = {"mode": args.mode, "status": "Starting", "environment": "E0", "planned_measured": len(measured),
                "warmup_count": len(warmup), "speed_gate": False, "max_attempts": 2, "attempt_timeout_s": 120,
                "source_sha256": digest(source), "engine_sha256": digest(exe),
                "client_sha256": digest(Path(__file__)), "common_client_sha256": digest(Path(common.__file__)),
                "model_path": str(model_path), "model_size_bytes": model_path.stat().st_size,
                "model_mtime_ns": model_path.stat().st_mtime_ns, "model_sha256": None,
                "configuration": config, "python": sys.version,
                "settings_note": "Retains installed context/KV/prefill/speculation/expert settings; disables vision and prompt/conversation reuse. Original prompts/seeds reused, GBNF converted to strict JSON Schema. Server load and warmup excluded from request latency."}
    save(folder / "manifest.json", manifest)
    print("Run folder: " + str(folder), flush=True)
    proc = collector = None
    base = f"http://127.0.0.1:{args.port}"
    env = dict(os.environ)
    env["PATH"] = r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.1\bin" + os.pathsep + env.get("PATH", "")
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with (folder / "server.log").open("w", encoding="utf-8") as log:
            proc = subprocess.Popen([str(exe), "serve", "--config", str(folder / "basalt_config.json")], cwd=release, env=env,
                                    stdout=log, stderr=subprocess.STDOUT, creationflags=hidden)
        deadline = time.monotonic() + 900
        while True:
            if proc.poll() is not None:
                raise RuntimeError("Basalt exited. See server.log")
            try:
                health = get_json(base + "/health")
                if health.get("loaded") and not health.get("loading"):
                    break
            except (OSError, ValueError):
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("Basalt load exceeded 900 seconds")
            time.sleep(1)
        save(folder / "server_status_before.json", get_json(base + "/v1/status"))
        save(folder / "server_props.json", get_json(base + "/props"))
        # Query parent links once, outside the timed workload, and sample only our tree.
        snapshot = subprocess.run(["powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name | ConvertTo-Json -Compress"],
            capture_output=True, text=True, check=True, creationflags=hidden)
        processes = json.loads(snapshot.stdout)
        pids = {proc.pid}
        while True:
            expanded = pids | {p["ProcessId"] for p in processes if p["ParentProcessId"] in pids}
            if expanded == pids:
                break
            pids = expanded
        save(folder / "owned_processes.json", [p for p in processes if p["ProcessId"] in pids])
        with (folder / "resource_collector.log").open("w") as log:
            collector = subprocess.Popen([sys.executable, str(ROOT / "Tools/collect_resources.py"),
                "--seconds", "86400", "--interval", "0.5", "--output", str(folder / "resources.jsonl"),
                "--stop-file", str(folder / "resource.stop"),
                *[v for pid in sorted(pids) for v in ("--pid", str(pid))]], stdout=log, stderr=subprocess.STDOUT, creationflags=hidden)
        manifest["status"] = "Running"
        save(folder / "manifest.json", manifest)
        for index, task in enumerate(warmup + measured):
            common.check_unreal_closed()
            request_id = f"B{index:04d}"
            row = {"request_id": request_id, "case_id": task["case"]["caseId"], "case": task["case"],
                   "is_warmup": index < len(warmup), "repeat_index": task["repeat_index"],
                   "t_0": time.perf_counter(), "utc_started": datetime.now(timezone.utc).isoformat(),
                   "llm_generation_succeeded": False, "status": "Failed", "dialogue": "", "error": "",
                   "ready_s": None, "evaluation_id": None, "protocol_issues": []}
            for number in range(2):
                common.probe(base + "/slots", True, 120)
                payload = payload_for(task, model["alias"])
                payload["seed"] += number * 10000
                stem = f"{request_id}_a{number + 1}"
                save(folder / "raw" / (stem + "_request.json"), payload)
                result, raw, content = common.attempt(base + "/v1/chat/completions", payload, 120)
                (folder / "raw" / (stem + "_response.txt")).write_text(raw, encoding="utf-8")
                usage, reasoning = stream_metadata(raw)
                issues = []
                if reasoning:
                    issues.append("ThinkingOutputObserved")
                cached = usage.get("prompt_tokens_details", {}).get("cached_tokens")
                if result["cache_tokens"] != 0 or cached not in (None, 0):
                    issues.append("PromptCacheNonzeroOrUnverified")
                row["protocol_issues"] = sorted(set(row["protocol_issues"] + issues))
                try:
                    row["dialogue"] = validate_response(result, raw, content, task["case"])
                    row.update(llm_generation_succeeded=True, status="Succeeded", error="")
                except (ValueError, TypeError, AttributeError) as error:
                    row["error"] = str(error)
                row.update(attempt_count=number + 1, ttft_client_s=result["ttft_client_s"], tps_server=result["tps_server"])
                append(folder / "attempts.jsonl", dict(result, request_id=request_id, attempt=number + 1,
                       seed=payload["seed"], usage=usage, reasoning=reasoning, protocol_issues=issues, validation_error=row["error"]))
                if row["llm_generation_succeeded"] or result["error"] == "Cancelled":
                    break
            row["ended_at"] = time.perf_counter()
            if row["llm_generation_succeeded"]:
                row["ready_s"] = row["ended_at"] - row["t_0"]
                row["evaluation_id"] = hashlib.sha256((row["case_id"] + "\0" + row["dialogue"]).encode()).hexdigest()[:16]
            elif "Timeout" in row["error"]:
                row["status"] = "TimedOut"
            append(folder / "requests.jsonl", row)
            print(f"{index + 1}/{len(warmup) + len(measured)} {row['case_id']} {row['status']} ready={row['ready_s']}", flush=True)
            if result["error"] == "Cancelled":
                raise KeyboardInterrupt
            if row["is_warmup"] and not row["llm_generation_succeeded"]:
                raise RuntimeError("Warmup failed; fix configuration before measurement")
            if row["protocol_issues"]:
                raise RuntimeError("Protocol verification failed: " + ", ".join(row["protocol_issues"]))
        save(folder / "server_status_after.json", get_json(base + "/v1/status"))
        manifest["status"] = "Completed"
    except BaseException as error:
        manifest.update(status="Interrupted" if isinstance(error, KeyboardInterrupt) else "Failed", error=str(error))
        raise
    finally:
        (folder / "resource.stop").touch()
        if collector:
            try:
                collector.wait(timeout=10)
            except subprocess.TimeoutExpired:
                collector.terminate()
                collector.wait(timeout=10)
        if proc and proc.poll() is None:
            # This PID was created above; never kill an existing user's server.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=hidden)
            proc.wait(timeout=15)
        save(folder / "manifest.json", manifest)
        summarize(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("smoke", "measured"), default="smoke")
    parser.add_argument("--basalt-home", type=Path, default=Path(r"D:\AISystem\Basalt"))
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument("--output", type=Path, default=ROOT / "결과/6_Basalt추가실험")
    parser.add_argument("--summarize", type=Path)
    args = parser.parse_args()
    if args.summarize:
        summarize(args.summarize.resolve())
    else:
        run(args)


if __name__ == "__main__":
    main()
