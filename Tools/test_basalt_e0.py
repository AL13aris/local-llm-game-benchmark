"""Regression checks for timing reuse, protocol detection and incomplete quality data."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_basalt_e0 as b


class Response(io.BytesIO):
    status = 200


class BasaltChecks(unittest.TestCase):
    def setUp(self):
        self.task = json.loads((b.ROOT / "Config/BasaltE0/cases.json").read_text(encoding="utf-8-sig"))["tasks"][0]

    def test_original_messages_and_constraints(self):
        p = b.payload_for(self.task, "orca")
        self.assertEqual(p["messages"], json.loads(self.task["payload"])["messages"])
        self.assertFalse(p["enable_thinking"])
        self.assertNotIn("grammar", p)
        self.assertEqual(p["response_format"]["json_schema"]["schema"]["properties"]["target_amount"]["const"], 5)

    def test_real_common_client_reads_basalt_stream(self):
        content = json.dumps({"quest_type": "fetch", "quest_text": "옷감이 부족하니 좀 구해 주세요.", "target_item_id": "Cloth", "target_amount": 5}, ensure_ascii=False)
        chunks = [{"choices": [{"delta": {"content": content}}]},
                  {"choices": [{"delta": {}, "finish_reason": "stop"}],
                   "timings": {"predicted_n": 20, "predicted_ms": 100, "cache_n": 0, "prompt_n": 70},
                   "usage": {"completion_tokens": 20, "prompt_tokens": 70, "prompt_tokens_details": {"cached_tokens": 0}}}]
        stream = "".join("data: " + json.dumps(c, ensure_ascii=False) + "\n\n" for c in chunks)
        with patch.object(b.common.urllib.request, "urlopen", return_value=Response((stream + "data: [DONE]\n\n").encode())):
            result, raw, text = b.common.attempt("http://test", {"stream": True}, 5)
        self.assertEqual(result["tps_server"], 200)
        self.assertIsNotNone(result["ttft_client_s"])
        self.assertEqual(b.stream_metadata(raw)[0]["prompt_tokens"], 70)
        self.assertEqual(b.validate_response(result, raw, text, self.task["case"]), "옷감이 부족하니 좀 구해 주세요.")
        with patch.object(b.common.urllib.request, "urlopen", return_value=Response(stream.encode())):
            result, _, _ = b.common.attempt("http://test", {"stream": True}, 5)
        self.assertIn("IncompleteStream", result["error"])

    def test_reasoning_and_truncation(self):
        self.assertEqual(b.stream_metadata('data: {"choices":[{"delta":{"reasoning_content":"hidden"}}]}\n\n')[1], "hidden")
        with self.assertRaisesRegex(ValueError, "Truncated"):
            b.validate_response({"error": "", "finish_reason": "length"}, "", "{}", self.task["case"])

    def test_failure_denominator_and_pending_quality(self):
        with tempfile.TemporaryDirectory(dir=b.ROOT / "Saved", prefix="basalt_test_") as tmp:
            root = Path(tmp)
            b.save(root / "manifest.json", {"mode": "smoke", "status": "Completed", "planned_measured": 2})
            row = {"request_id": "1", "case_id": "fetch_cloth_01", "case": self.task["case"], "is_warmup": False,
                   "llm_generation_succeeded": True, "evaluation_id": "key", "ready_s": 2, "t_0": 0, "ended_at": 2,
                   "dialogue": "옷감이 부족하니 좀 구해 주세요.", "status": "Succeeded"}
            b.append(root / "requests.jsonl", row)
            b.append(root / "requests.jsonl", dict(row, request_id="2", llm_generation_succeeded=False, ready_s=None, status="Failed"))
            with contextlib.redirect_stdout(io.StringIO()):
                s = b.summarize(root)
            self.assertEqual(s["within_5s_rate"], .5)
            self.assertIsNone(s["quality_pass_rate"])
            b.write_csv(root / "researcher.csv", b.FINAL_CSV, [("key", "O", "O")])
            with contextlib.redirect_stdout(io.StringIO()):
                s = b.summarize(root)
            self.assertEqual(s["quality_pass_rate"], .5)
            self.assertEqual(s["quality_and_within_5s_rate"], .5)
            self.assertIn("O,O", (root / "researcher.csv").read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
