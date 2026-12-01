"""Run real UE process against a local HTTP fixture; no model inference is tested."""
import json
import pathlib
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENGINE = pathlib.Path(r"C:\Program Files\Epic Games\UE_5.7\Engine\Binaries\Win64\UnrealEditor-Cmd.exe")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def main():
    out = ROOT / "Saved" / "Validation"
    out.mkdir(parents=True, exist_ok=True)
    server = subprocess.Popen([sys.executable, str(ROOT / "Tools/fixture_server.py")], creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL)
    results = []
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen("http://127.0.0.1:18080/health", timeout=.5).close()
                break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Fixture did not start")
        base = json.loads((ROOT / "Config/BenchmarkExample.json").read_text(encoding="utf-8"))
        for name, stream, retries, timeout in [("normal", False, 0, 3), ("stream", True, 0, 3), ("retry", False, 1, 3), ("invalid", False, 1, 3), ("timeout", False, 0, .2)]:
            cfg = dict(base, bUseMock=False, bDevelopmentRun=True, bStream=stream, modelID="TEST_FIXTURE_NOT_A_MODEL", repeatCount=1, warmupCount=0,
                       maxRetries=retries, attemptTimeoutSeconds=timeout, requestTimeoutSeconds=10, idleTimeoutSeconds=10, cooldownSeconds=.02)
            cfg.update(endpoint=f"http://127.0.0.1:18080/{name}", healthURL="http://127.0.0.1:18080/health", slotsURL="http://127.0.0.1:18080/slots")
            cfg["cases"] = base["cases"][:1]
            path = out / f"{name}.json"
            path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            before = set((ROOT / "Saved/BenchmarkResults").glob("*"))
            log = out / f"{name}.log"
            args = [str(ENGINE), str(ROOT / "Benchmark.uproject"), "/Engine/Maps/Entry", "-game", "-nullrhi", "-nosound", "-unattended", "-nop4", "-nosplash",
                    "-BenchmarkAutoRun", "-BenchmarkHeadless", "-BenchmarkQuit", f"-BenchmarkConfig={path}", f"-abslog={log}"]
            proc = subprocess.run(args, timeout=60, creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            created = set((ROOT / "Saved/BenchmarkResults").glob("*")) - before
            assert len(created) == 1, (name, "missing/duplicate run", proc.returncode)
            run = created.pop()
            requests = [json.loads(x) for x in (run / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
            attempts = [json.loads(x) for x in (run / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
            assert len(requests) == 1, (name, requests)
            req = requests[0]
            assert req["phase"] == "Development" and req["dialogue_provided"] is None
            assert len(attempts) == req["attempt_count"]
            assert {a["request_id"] for a in attempts} == {req["request_id"]}
            assert [a["attempt_index"] for a in attempts] == list(range(len(attempts)))
            if name in ("normal", "stream", "retry"):
                assert req["llm_generation_succeeded"] and req["status"] == "Succeeded", (name, req)
                assert proc.returncode == 0
                assert req["source"] == ("LLMAfterRetry" if name == "retry" else "LLMFirstAttempt")
                if name == "stream":
                    assert attempts[0]["ttft_client_s"] is not None and attempts[0]["tps_server"] == 200
                else:
                    assert attempts[-1]["ttft_client_s"] is None
            else:
                assert not req["llm_generation_succeeded"] and req["source"] == "Fallback", (name, req)
                assert req["status"] == ("TimedOut" if name == "timeout" else "Failed")
                # UE's graceful shutdown can return zero even after RequestExitWithStatus.
                # The explicit run result and saved request are authoritative.
                assert "BENCHMARK_RUN_FINISHED success=0" in log.read_text(encoding="utf-8", errors="replace")
            results.append({"test": name, "passed": True, "run": str(run), "attempts": len(attempts), "status": req["status"]})
            print(json.dumps(results[-1]), flush=True)
        (out / "pipeline_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
