"""Download and check size and header of registered GGUF files without running UE or inference."""
import argparse
import json
import pathlib
import time
import uuid
from datetime import datetime, timezone

import run_all_models as batch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1])
    parser.add_argument("--registry", type=pathlib.Path)
    parser.add_argument("--model", action="append", dest="models")
    args = parser.parse_args()
    root = args.project_root.resolve()
    registry = batch.read_json(args.registry or root / "Config/BenchmarkModels.json")
    models = batch.validate_registry(root, registry, args.models)
    with batch.batch_lock(root / "Saved/BenchmarkBatches"):
        report_root = root / "Saved/ModelPreparation"
        report_root.mkdir(parents=True, exist_ok=True)
        name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:10]
        report_path = report_root / (name + ".json")
        report = dict(started_utc=batch.utc(), status="Downloading", models=[])
        batch.save_json(report_path, report)
        print(f"DOWNLOAD_REPORT={report_path}", flush=True)
        print(f"Registered models: {len(models)}, total {sum(m['sizeBytes'] for m in models) / 1e9:.2f} GB", flush=True)
        try:
            for index, model in enumerate(models, 1):
                print(f"[{index}/{len(models)}] {model.get('label', model['id'])}", flush=True)
                row = dict(id=model["id"], repository=model.get("repository"), revision=model.get("revision"),
                           expected_sha256=model["sha256"], size_bytes=model["sizeBytes"], status="Downloading")
                report["models"].append(row)
                batch.save_json(report_path, report)
                for attempt in range(3):
                    try:
                        path, digest = batch.ensure_model(root, model, True, lambda: None)
                        row.update(status="Ready", path=str(path), actual_sha256=digest,
                                   model_file_check="SizeAndGGUFHeaderOnly", checked_utc=batch.utc())
                        break
                    except batch.ModelProblem as error:
                        row.update(status=error.status, detail=str(error))
                        break
                    except OSError as error:
                        row.update(status="NetworkOrIOError", detail=str(error), attempt=attempt + 1)
                        print(f"Transfer attempt {attempt + 1} failed: {error}", flush=True)
                        if attempt < 2:
                            time.sleep(2)
                batch.save_json(report_path, report)
                print(f"  -> {row['status']}", flush=True)
            report["status"] = "Ready" if all(m["status"] == "Ready" for m in report["models"]) else "Incomplete"
        except KeyboardInterrupt:
            report["status"] = "Cancelled"
            raise
        finally:
            report["ended_utc"] = batch.utc()
            batch.save_json(report_path, report)
            print(f"DOWNLOAD_REPORT={report_path}", flush=True)
        return 0 if report["status"] == "Ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
