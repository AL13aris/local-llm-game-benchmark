"""Local protocol test fixture. This is NOT an LLM and produces no model benchmark data."""
import argparse
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

lock = threading.Lock()
active = 0
counts = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def json_reply(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.json_reply({"status": "ok"})
        elif self.path == "/slots":
            with lock:
                busy = active > 0
            self.json_reply([{"id": 0, "is_processing": busy}])
        else:
            self.json_reply({"error": "not found"}, 404)

    def do_POST(self):
        global active
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            active += 1
            counts[self.path] = counts.get(self.path, 0) + 1
            number = counts[self.path]
        try:
            if "timeout" in self.path:
                time.sleep(2)
            if ("retry" in self.path and "gate" not in self.path and number == 1) or ("retry_gate" in self.path and number == 4):
                return self.json_reply({"error": "fixture transient error"}, 503)
            if "invalid" in self.path or ("failed_gate" in self.path and number > 3):
                content = "not a valid dialogue JSON"
            else:
                grammar = payload["grammar"].replace('\\"', '"')
                item = re.search(r'"target_item_id":"([A-Za-z0-9_-]+)"', grammar).group(1)
                amount = int(re.search(r'"target_amount":(\d+)', grammar).group(1))
                kind = "sell" if '"quest_type":"sell"' in grammar else "fetch"
                content = json.dumps({"quest_type": kind, "quest_text": "검증용 모의 서버 대사입니다.", "target_item_id": item, "target_amount": amount}, ensure_ascii=False)
            timing = {"predicted_n": 20, "predicted_ms": 100, "prompt_n": 40, "cache_n": 0}
            if "cold_then_fast" in self.path:
                tps = 1 if number <= 3 else [6, 4, 7][number - 4] if number <= 6 else 20
                timing["predicted_ms"] = 20000 / tps
            elif "slow_gate" in self.path:
                timing["predicted_ms"] = 20000 / 4.9
            elif "boundary_gate" in self.path:
                timing["predicted_ms"] = 4000
            elif "missing_gate" in self.path:
                timing = {}
            if not payload.get("stream"):
                return self.json_reply({"choices": [{"message": {"content": content}, "finish_reason": "stop"}], "timings": timing})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            events = [{"choices": [{"delta": {"role": "assistant", "content": ""}}]}]
            events += [{"choices": [{"delta": {"content": ch}}]} for ch in content]
            events.append({"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": timing})
            for event in events:
                raw = ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode()
                # Three-byte chunks also split SSE fields and Korean UTF-8 characters.
                for start in range(0, len(raw), 3):
                    self.wfile.write(raw[start:start + 3])
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            with lock:
                active -= 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18080)
    args = parser.parse_args()
    print(f"TEST FIXTURE ONLY http://127.0.0.1:{args.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
