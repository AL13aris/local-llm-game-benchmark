"""Common request client for E0 and UE physics load stages. Standard library only.

Example: python Tools/run_e0.py --source Saved/BenchmarkResults/<run> --model-id <chosen-model>
Default outputs are Development. Add --measured only after fixing experiment conditions.
"""
import argparse
import csv
import ctypes
import io
import json
import math
import os
import pathlib
import statistics
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone


def pick(mapping, name, default=None):
    return next((v for k, v in mapping.items() if k.lower() == name.lower()), default)


def check_unreal_closed():
    if os.name == 'nt':
        # Avoid launching tasklist twice for every request; it changes CPU load and test pacing.
        from ctypes import wintypes
        class ProcessEntry(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                        ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                        ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
                        ('exe', wintypes.WCHAR * 260)]
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateToolhelp32Snapshot(2, 0)
        if handle == ctypes.c_void_p(-1).value:
            raise OSError('Cannot verify Unreal process absence')
        try:
            entry = ProcessEntry()
            entry.size = ctypes.sizeof(entry)
            ok = kernel.Process32FirstW(handle, ctypes.byref(entry))
            if not ok:
                raise OSError('Cannot read process snapshot')
            while ok:
                if entry.exe.lower().startswith(('unrealeditor', 'benchmark')):
                    raise RuntimeError('E0 requires Unreal and Benchmark processes to be closed: ' + entry.exe)
                ok = kernel.Process32NextW(handle, ctypes.byref(entry))
        finally:
            kernel.CloseHandle(handle)
        return
    result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
    for row in csv.reader(io.StringIO(result.stdout)):
        if row and (row[0].lower().startswith("unrealeditor") or row[0].lower().startswith("benchmark")):
            raise RuntimeError("E0 requires Unreal and Benchmark processes to be closed: " + row[0])


def probe(url, idle, timeout):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=min(3, max(.01, deadline - time.perf_counter()))) as response:
                data = json.load(response)
            if (isinstance(data, list) and data and all(x.get("is_processing") is False for x in data)) if idle else data.get("status") == "ok":
                return
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        time.sleep(.1)
    raise TimeoutError("Server idle/ready unverified")


def attempt(url, payload, timeout):
    result = {"t_s": time.perf_counter(), "t_f": None, "t_e": None, "http_status": None,
              "error": "", "finish_reason": "", "ttft_client_s": None, "tps_server": None,
              "predicted_tokens": None, "predicted_ms": None, "prompt_tokens": None, "cache_tokens": None}
    content, raw, timing, done = "", [], {}, False
    deadline = result["t_s"] + timeout
    try:
        request = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result["http_status"] = response.status
            if payload.get("stream"):
                event = []
                for raw_line in response:
                    at = time.perf_counter()
                    if at >= deadline:
                        raise TimeoutError("AttemptTimeout")
                    line = raw_line.decode("utf-8").rstrip("\r\n")
                    raw.append(raw_line.decode("utf-8"))
                    if line.startswith("data:"):
                        event.append(line[5:].lstrip())
                    elif not line and event:
                        text = "\n".join(event)
                        event.clear()
                        if text == "[DONE]":
                            done = True
                            break
                        chunk = json.loads(text)
                        if "error" in chunk:
                            raise ValueError("ServerStreamError")
                        timing.update(chunk.get("timings", {}))
                        if chunk.get("choices"):
                            choice = chunk["choices"][0]
                            delta = choice.get("delta", {})
                            part = delta.get("content") or ""
                            reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                            if result["t_f"] is None and (part or reasoning):
                                result["t_f"] = at
                            content += part
                            if choice.get("finish_reason"):
                                result["finish_reason"] = choice["finish_reason"]
                if not done:
                    raise ValueError("IncompleteStream")
            else:
                raw = [response.read().decode("utf-8")]
                if time.perf_counter() >= deadline:
                    raise TimeoutError("AttemptTimeout")
                outer = json.loads(raw[0])
                timing = outer.get("timings", {})
                choice = outer["choices"][0]
                content = choice["message"]["content"]
                result["finish_reason"] = choice.get("finish_reason", "")
    except KeyboardInterrupt:
        result["error"] = "Cancelled"
    except urllib.error.HTTPError as error:
        result["http_status"] = error.code
        raw = [error.read().decode("utf-8", errors="replace")]
        result["error"] = "HttpStatusError"
    except (TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError) as error:
        result["error"] = "AttemptTimeout" if isinstance(error, TimeoutError) else type(error).__name__ + ": " + str(error)
    result["t_e"] = time.perf_counter()
    if result["t_f"] is not None:
        result["ttft_client_s"] = result["t_f"] - result["t_s"]
    for source, target in [("predicted_n", "predicted_tokens"), ("predicted_ms", "predicted_ms"), ("prompt_n", "prompt_tokens"), ("cache_n", "cache_tokens")]:
        value = timing.get(source)
        if isinstance(value, (int, float)) and value >= 0:
            result[target] = value
    if result["predicted_ms"] and result["predicted_tokens"] is not None:
        result["tps_server"] = result["predicted_tokens"] / (result["predicted_ms"] / 1000)
    return result, "".join(raw), content


def validate(content, case, finish):
    if finish != "stop":
        raise ValueError("Truncated" if finish == "length" else "UnexpectedFinishReason")
    data = json.loads(content)
    if not isinstance(data.get("quest_text"), str) or not data["quest_text"].strip():
        raise ValueError("EmptyDialogue")
    if data.get("target_item_id") != pick(case, "itemID") or data.get("target_amount") != pick(case, "targetAmount") or data.get("quest_type") != pick(case, "questType").lower():
        raise ValueError("MismatchedQuestFields")
    return data["quest_text"]


def process_alive(pid):
    if not pid:
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_uint32()
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel.CloseHandle(handle)


def read_load_heartbeat(path):
    # UE's Windows file replacement can briefly remove the destination. Retry only
    # transient reads; keep the existing PID/stage/staleness checks unchanged.
    deadline = time.monotonic() + 0.25
    while True:
        try:
            with path.open('r', encoding='utf-8') as stream:
                state = json.load(stream)
                age = time.time() - os.fstat(stream.fileno()).st_mtime
            return state, age
        except (FileNotFoundError, PermissionError, json.JSONDecodeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.005)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=pathlib.Path)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--output", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1] / "Saved/BenchmarkResults")
    parser.add_argument("--measured", action="store_true")
    from matrix_plan import CLIENT_STAGES
    parser.add_argument("--environment", choices=list(CLIENT_STAGES), default="E0")
    parser.add_argument("--condition-id")
    parser.add_argument("--load-pid", type=int)
    parser.add_argument("--load-heartbeat", type=pathlib.Path)
    parser.add_argument("--stop-file", type=pathlib.Path)
    parser.add_argument("--output-directory", type=pathlib.Path)
    parser.add_argument("--require-uncached",action="store_true")
    args = parser.parse_args()
    def guard():
        if args.stop_file and args.stop_file.exists():
            raise RuntimeError("CancelledByStopFile")
        if args.environment == "E0":
            check_unreal_closed()
        else:
            if not process_alive(args.load_pid) or not args.load_heartbeat:
                raise RuntimeError("LoadProcessNotRunning")
            state, age = read_load_heartbeat(args.load_heartbeat)
            if not state.get("ready") or state.get("stage") != CLIENT_STAGES[args.environment] or age > 10:
                raise RuntimeError("LoadStageNotReadyOrHeartbeatStale")
    guard()
    manifest = json.loads((args.source / "manifest.json").read_text(encoding="utf-8"))
    export = json.loads((args.source / "cases.json").read_text(encoding="utf-8"))
    settings = manifest["settings"]
    gate_enabled = pick(settings, "bEnableSpeedGate", False)
    probe_count = pick(settings, "speedProbeCount", 3)
    minimum_tps = pick(settings, "minTokensPerSecond", 15)
    retry_seed_offset = pick(settings, "retrySeedOffset", 10000)
    if type(retry_seed_offset) is not int or retry_seed_offset <= 0:
        raise ValueError("retrySeedOffset must be a positive integer")
    tasks = export["tasks"]
    if gate_enabled:
        phases = [0 if t.get("is_warmup") else 1 if t.get("is_speed_probe") else 2 for t in tasks]
        if (not phases or phases != sorted(phases) or 0 not in phases or 2 not in phases or
                phases.count(1) != probe_count or not math.isfinite(minimum_tps) or minimum_tps <= 0):
            raise ValueError("Speed gate requires ordered warmup, speed probes, and main tasks")
    main_count = sum(not t.get("is_warmup", False) and not t.get("is_speed_probe", False) for t in tasks)
    if pick(settings, "totalRequestCount", 0) > 0 and main_count != pick(settings, "totalRequestCount"):
        raise ValueError("Exported main request count differs from configured total")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex
    output = args.output_directory or args.output / run_id
    (output / "raw").mkdir(parents=True, exist_ok=False)
    manifest.update(run_id=run_id, source_run_id=manifest["run_id"], environment=args.environment, requires_presentation=False, mock=False,
                    model_id=args.model_id, request_client="run_condition.py (identical for every condition)", clock="Python perf_counter seconds; do not subtract UE timestamps", utc_started=datetime.now(timezone.utc).isoformat())
    overrides = dict(bUseMock=False, bDevelopmentRun=not args.measured, modelID=args.model_id,
                     environmentID=args.environment, conditionID=args.condition_id or args.environment + "_" + pick(settings, "conditionId", ""))
    settings = {key: value for key, value in settings.items() if key.lower() not in {k.lower() for k in overrides}}
    settings.update(overrides)
    manifest["settings"] = settings
    manifest["load_pid"] = args.load_pid
    manifest["load_heartbeat"] = str(args.load_heartbeat) if args.load_heartbeat else None
    manifest["null_rhi"] = False if args.environment == "E0" else None
    manifest["ui_timestamp"] = "Not applicable: identical external request client; UE provides the physics/render workload"
    manifest["source_ue_environment"] = {key: manifest.pop(key) for key in ("engine", "map", "graphics_cvars", "null_rhi", "render_offscreen", "requested_actor_count") if key in manifest}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "cases.json").write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
    for name in ("attempts.jsonl", "requests.jsonl", "skipped_requests.jsonl"):
        (output / name).write_text("", encoding="utf-8")

    def row(name, data):
        with (output / name).open("a", encoding="utf-8") as file:
            file.write(json.dumps(dict(data, run_id=run_id), ensure_ascii=False) + "\n")

    idle_timeout = pick(settings, "idleTimeoutSeconds", 30)
    speed_samples, gate_evaluated, probe_failed, finish_reason = [], False, False, "Completed"
    row("events.jsonl", {"event": "RunStarted", "utc": datetime.now(timezone.utc).isoformat()})
    try:
        probe(pick(settings, "healthURL"), False, idle_timeout)
        for task_index, task in enumerate(tasks):
            guard()
            probe(pick(settings, "slotsURL"), True, idle_timeout)
            if gate_enabled and not gate_evaluated and not task.get("is_warmup") and not task.get("is_speed_probe"):
                gate_evaluated = True
                median_tps = None
                if probe_failed:
                    decision = "PreflightFailed"
                elif len(speed_samples) != probe_count:
                    decision = "PreflightMetricsUnavailable"
                else:
                    median_tps = statistics.median(speed_samples)
                    decision = "SkippedLowTPS" if median_tps < minimum_tps else "Passed"
                eligibility = dict(run_id=run_id, status=decision, method="median_first_attempt_server_tps_after_warmup",
                                   minimum_tps=minimum_tps, comparison="median < minimum_tps; equality passes",
                                   expected_samples=probe_count, valid_samples=len(speed_samples), probe_tps=speed_samples,
                                   median_tps=median_tps, planned_main_requests=main_count,
                                   skipped_main_requests=0 if decision == "Passed" else main_count)
                (output / "eligibility.json").write_text(json.dumps(eligibility, ensure_ascii=False, indent=2), encoding="utf-8")
                row("events.jsonl", dict(event="SpeedGateEvaluated", detail=decision))
                if decision != "Passed":
                    for index in range(task_index, len(tasks)):
                        skipped = tasks[index]
                        row("skipped_requests.jsonl", dict(planned_task_index=index, case_id=pick(skipped["case"], "caseID"),
                            phase="Measured" if args.measured else "Development", repeat_index=skipped["repeat_index"],
                            status="NotRun", reason=decision, request_sent=False, attempt_count=0,
                            tps_server=None, ttft_client_s=None))
                    finish_reason = decision
                    break
            cooldown = pick(settings, "cooldownSeconds", 0)
            if cooldown > 0:
                time.sleep(cooldown)
            request_id = uuid.uuid4().hex
            case = task["case"]
            payload = json.loads(task["payload"])
            started = time.perf_counter()
            current = {"request_id": request_id, "planned_task_index": task_index, "utc_started": datetime.now(timezone.utc).isoformat(), "case_id": pick(case, "caseID"), "repeat_index": task["repeat_index"],
                       "is_warmup": task.get("is_warmup", task["phase"] == "Warmup"), "t_0": started, "t_i": None, "t_u": None,
                       "is_speed_probe": task.get("is_speed_probe", False),
                       "t_v": None, "wait_s": None, "dialogue_s": None, "dialogue_provided": None,
                       "requested_seed": payload.get("seed"), "effective_seed_verification": "Unknown",
                       "llm_generation_succeeded": False, "source": "None", "status": "Failed", "dialogue": "", "error": ""}
            current["phase"] = ("Warmup" if current["is_warmup"] else "Measured") if args.measured else "Development"
            if current["is_speed_probe"]:
                current["phase"] = "SpeedProbe"
            attempts = []
            stop_after_request = False
            for index in range(pick(settings, "maxRetries", 0) + 1):
                remaining = pick(settings, "requestTimeoutSeconds", 90) - (time.perf_counter() - started)
                if remaining <= 0:
                    current["error"] = "RequestTimeout"
                    break
                attempt_payload = payload
                if index and type(payload.get("seed")) is int:
                    attempt_payload = dict(payload, seed=payload["seed"] + index * retry_seed_offset)
                result, raw, content = attempt(pick(settings, "endpoint"), attempt_payload, min(remaining, pick(settings, "attemptTimeoutSeconds", 30)))
                result["requested_seed"] = attempt_payload.get("seed")
                result.update(request_id=request_id, attempt_index=index, protocol_valid=False)
                stem = f"raw/{request_id}_{index}"
                result.update(raw_request=stem + "_request.json", raw_response=stem + "_response.txt")
                if not result["error"]:
                    try:
                        current["dialogue"] = validate(content, case, result["finish_reason"])
                        if args.require_uncached:
                            if result['cache_tokens'] is None:raise ValueError('PromptCacheMetricsUnavailable')
                            if result['cache_tokens']!=0:raise ValueError('PromptCacheReuseDetected')
                            result['prompt_cache_verified']=True
                        result["protocol_valid"] = True
                    except (ValueError, KeyError, TypeError, AttributeError) as error:
                        result["error"] = str(error)
                attempts.append((result, raw, attempt_payload))
                current["error"] = result["error"]
                if result["error"] in ("Cancelled","PromptCacheMetricsUnavailable","PromptCacheReuseDetected"):
                    stop_after_request = True
                    break
                if result["protocol_valid"]:
                    current.update(llm_generation_succeeded=True, status="Succeeded", source="LLMFirstAttempt" if index == 0 else "LLMAfterRetry", t_v=time.perf_counter())
                    break
                if index < pick(settings, "maxRetries", 0):
                    try:
                        probe(pick(settings, "slotsURL"), True, min(idle_timeout, max(.01, remaining)))
                    except TimeoutError:
                        current["error"] = "ServerIdleTimeout"
                        stop_after_request = True
                        break
                    cooldown = pick(settings, "cooldownSeconds", 0)
                    if cooldown > 0:
                        time.sleep(cooldown)
            if not current["llm_generation_succeeded"]:
                current["status"] = "TimedOut" if "Timeout" in current["error"] else "Failed"
                if current["error"] == "Cancelled":
                    current["status"] = "Cancelled"
                if pick(settings, "bUseFallback", False) and current["status"] != "Cancelled":
                    item = pick(case, "itemDisplayName")
                    current.update(source="Fallback", dialogue=f"요즘 {item} 물량이 부족해서 말이야, 좀 구해다 줄 수 있겠나?" if pick(case, "questType").lower() == "fetch" else f"{item} 재고가 많이 쌓였는데, 좀 사가지 않겠나?", t_v=time.perf_counter())
            current.update(attempt_count=len(attempts), ended_at=time.perf_counter(), utc_ended=datetime.now(timezone.utc).isoformat())
            current["ready_s"] = current["t_v"] - started if current["t_v"] is not None else None
            for result, raw, attempt_payload in attempts:
                (output / result["raw_request"]).write_text(json.dumps(attempt_payload, ensure_ascii=False), encoding="utf-8")
                (output / result["raw_response"]).write_text(raw, encoding="utf-8")
                row("attempts.jsonl", result)
            row("requests.jsonl", current)
            if current["is_speed_probe"]:
                if not attempts or not attempts[0][0]["protocol_valid"] or not current["llm_generation_succeeded"]:
                    probe_failed = True
                else:
                    tps = attempts[0][0]["tps_server"]
                    if isinstance(tps, (int, float)) and math.isfinite(tps) and tps > 0:
                        speed_samples.append(tps)
            if stop_after_request:
                raise RuntimeError("Run stopped after preserving request: " + current["error"])
            probe(pick(settings, "slotsURL"), True, idle_timeout)
            guard()
        row("events.jsonl", {"event": "RunFinished", "reason": finish_reason})
    except BaseException as error:
        row("events.jsonl", {"event": "RunAborted", "error": str(error)})
        raise
    print(output)


if __name__ == "__main__":
    main()
