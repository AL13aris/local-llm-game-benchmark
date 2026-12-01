"""llama-server process stand-in for batch integration tests. NOT AN LLM."""
import argparse
import json
import pathlib
from http.server import ThreadingHTTPServer
from fixture_server import Handler


class BatchHandler(Handler):
    def do_GET(self):
        if self.path == "/v1/models":
            return self.json_reply({"data": [{"id": self.server.model_alias}]})
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith('/slots/') and self.path.endswith('?action=erase'):
            previous=getattr(self.server,'cached_tokens',0)
            self.server.cached_tokens=0
            return self.json_reply({'id_slot':0,'n_erased':previous})
        self.path = "/" + self.server.fixture_mode
        result=super().do_POST()
        self.server.cached_tokens=20
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="store_true")
    parser.add_argument("-m", "--model", type=pathlib.Path)
    parser.add_argument("--alias")
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--host", default="127.0.0.1")
    args, _ = parser.parse_known_args()
    if args.version:
        print("TEST_FIXTURE_NOT_A_MODEL version 1")
        return 0
    if not args.alias.startswith("TEST_") or args.host != "127.0.0.1":
        raise ValueError("Fixture accepts local TEST_ aliases only")
    data = json.loads(args.model.read_bytes()[4:].decode("utf-8"))
    if data["mode"] == "load_failure":
        print("TEST FIXTURE: simulated model load failure", flush=True)
        return 7
    server = ThreadingHTTPServer((args.host, args.port), BatchHandler)
    server.model_alias = args.alias
    server.fixture_mode = data["mode"]
    server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
