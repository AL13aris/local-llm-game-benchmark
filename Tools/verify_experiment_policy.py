"""Test warmup exclusion, 100-request budget and speed gate using synthetic HTTP timings only."""
import json
import pathlib
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENGINE = pathlib.Path(r"C:\Program Files\Epic Games\UE_5.7\Engine\Binaries\Win64\UnrealEditor-Cmd.exe")
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SCENARIOS = [
    ("cold_then_fast", 100, "Passed", 6.0),
    ("slow_gate", 100, "SkippedLowTPS", 4.9),
    ("boundary_gate", 2, "Passed", 5.0),
    ("missing_gate", 100, "PreflightMetricsUnavailable", None),
    ("failed_gate", 100, "PreflightFailed", None),
    ("retry_gate", 100, "PreflightFailed", None),
]


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def check_run(run, name, count, expected, median):
    rows = read_rows(run / "requests.jsonl")
    attempts = read_rows(run / "attempts.jsonl")
    skipped = read_rows(run / "skipped_requests.jsonl")
    eligibility = json.loads((run / "eligibility.json").read_text(encoding="utf-8"))
    assert eligibility["status"] == expected, eligibility
    if median is None:
        assert eligibility["median_tps"] is None
    else:
        assert abs(eligibility["median_tps"] - median) < 1e-6
    warmups = [r for r in rows if r["is_warmup"]]
    probes = [r for r in rows if r["is_speed_probe"]]
    main = [r for r in rows if not r["is_warmup"] and not r["is_speed_probe"]]
    assert len(warmups) == 3 and len(probes) == 3
    assert len(main) == (count if expected == "Passed" else 0)
    assert len(skipped) == (0 if expected == "Passed" else count)
    assert eligibility["planned_main_requests"] == count
    for row in skipped:
        assert row["reason"] == expected and not row["request_sent"]
        assert row["attempt_count"] == 0 and row["tps_server"] is None
    if name == "cold_then_fast":
        warm_ids = {r["request_id"] for r in warmups}
        assert all(a["tps_server"] == 1 for a in attempts if a["request_id"] in warm_ids)
        assert len(eligibility["probe_tps"]) == 3
        assert all(abs(actual - expected) < 1e-6 for actual, expected in zip(eligibility["probe_tps"], [6, 4, 7]))
        counts = {}
        for r in main:
            counts[r["case_id"]] = counts.get(r["case_id"], 0) + 1
        assert sorted(counts.values()) == [50, 50]
    if name == "retry_gate":
        assert probes[0]["attempt_count"] == 2 and probes[0]["llm_generation_succeeded"]
    assert len(attempts) == sum(r["attempt_count"] for r in rows)
    assert len({r["request_id"] for r in rows}) == len(rows)
    return dict(test=name, passed=True, run=str(run), status=expected,
                warmups=len(warmups), probes=len(probes), main=len(main), skipped=len(skipped))


def main():
    validation = ROOT / "Saved/Validation"
    validation.mkdir(parents=True, exist_ok=True)
    server = subprocess.Popen([sys.executable, str(ROOT / "Tools/fixture_server.py")],
                              creationflags=FLAGS, stdout=subprocess.DEVNULL)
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
        for name, count, expected, median in SCENARIOS:
            cfg = dict(base, bUseMock=False, bDevelopmentRun=True, bStream=True,
                       modelID="TEST_FIXTURE_NOT_A_MODEL", totalRequestCount=count, warmupRequestCount=3,
                       bEnableSpeedGate=True, speedProbeCount=3, minTokensPerSecond=5,
                       maxRetries=1, attemptTimeoutSeconds=3, requestTimeoutSeconds=10,
                       idleTimeoutSeconds=10, cooldownSeconds=0)
            cfg.update(endpoint=f"http://127.0.0.1:18080/{name}",
                       healthURL="http://127.0.0.1:18080/health", slotsURL="http://127.0.0.1:18080/slots")
            path = validation / f"policy_{name}.json"
            path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            before = set((ROOT / "Saved/BenchmarkResults").glob("*"))
            args = [str(ENGINE), str(ROOT / "Benchmark.uproject"), "/Engine/Maps/Entry", "-game", "-nullrhi",
                    "-nosound", "-unattended", "-nop4", "-nosplash", "-BenchmarkAutoRun", "-BenchmarkHeadless",
                    "-BenchmarkQuit", f"-BenchmarkConfig={path}", f"-abslog={validation / ('policy_' + name + '.log')}"]
            subprocess.run(args, timeout=100, creationflags=FLAGS, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            created = set((ROOT / "Saved/BenchmarkResults").glob("*")) - before
            assert len(created) == 1, (name, created)
            ue_run = created.pop()
            results.append(dict(check_run(ue_run, name, count, expected, median), backend="UE"))
            print(json.dumps(results[-1]), flush=True)

            # Use a separate fixture URL so its synthetic cold-start counter starts at zero.
            source = validation / ("e0_source_" + name)
            source.mkdir(exist_ok=True)
            manifest = json.loads((ue_run / "manifest.json").read_text(encoding="utf-8"))
            manifest["settings"]["endpoint"] = f"http://127.0.0.1:18080/e0_{name}"
            (source / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            (source / "cases.json").write_text((ue_run / "cases.json").read_text(encoding="utf-8"), encoding="utf-8")
            result = subprocess.run([sys.executable, str(ROOT / "Tools/run_e0.py"), "--source", str(source),
                                     "--model-id", "TEST_FIXTURE_NOT_A_MODEL"], capture_output=True, text=True,
                                    timeout=100, check=True, creationflags=FLAGS)
            e0_run = pathlib.Path(result.stdout.strip())
            results.append(dict(check_run(e0_run, name, count, expected, median), backend="E0"))
            print(json.dumps(results[-1]), flush=True)
        (validation / "experiment_policy_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
