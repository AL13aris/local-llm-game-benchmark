"""Validate E0 replay and Windows resource sampling with the local test fixture."""
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def main():
    validation = ROOT / "Saved/Validation"
    pipeline = json.loads((validation / "pipeline_results.json").read_text())
    source = pipeline[0]["run"]
    server = subprocess.Popen([sys.executable, str(ROOT / "Tools/fixture_server.py")], creationflags=FLAGS, stdout=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen("http://127.0.0.1:18080/health", timeout=.5).close()
                break
            except OSError:
                time.sleep(.1)
        result = subprocess.run([sys.executable, str(ROOT / "Tools/run_e0.py"), "--source", source, "--model-id", "TEST_FIXTURE_NOT_A_MODEL"],
                                capture_output=True, text=True, timeout=30, creationflags=FLAGS, check=True)
        run = pathlib.Path(result.stdout.strip())
        requests = [json.loads(line) for line in (run / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(requests) == 1 and requests[0]["status"] == "Succeeded"
        assert requests[0]["dialogue_provided"] is None and requests[0]["phase"] == "Development"
        resource_file = validation / ("resources_" + str(time.time_ns()) + ".jsonl")
        subprocess.run([sys.executable, str(ROOT / "Tools/collect_resources.py"), "--pid", str(os.getpid()), "--pid", "4294967294", "--seconds", "1", "--interval", ".3", "--output", str(resource_file)],
                       creationflags=FLAGS, check=True, timeout=15)
        samples = [json.loads(line) for line in resource_file.read_text().splitlines()]
        assert samples and samples[0]["processes"][0]["working_set_bytes"] > 0
        assert samples[0]["processes"][1]["working_set_bytes"] is None
        report = {"e0_fixture_passed": True, "e0_run": str(run), "resource_sampler_passed": True,
                  "resource_samples": len(samples), "resource_file": str(resource_file), "real_model_tested": False}
        (validation / "tools_results.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
