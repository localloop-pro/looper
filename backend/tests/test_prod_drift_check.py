"""Issue #248: local fake server only; no production access."""
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "prod_drift_check.py"
spec = importlib.util.spec_from_file_location("prod_drift_check", SCRIPT)
drift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drift)

LOCAL = {"paths": {"/health": {"get": {}}, "/a": {"get": {}, "post": {}}}}


def serve(live_spec, health=None):
    methods = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            methods.append(self.command)
            if self.path == "/openapi.json":
                body = json.dumps(live_spec).encode()
            elif self.path == "/health":
                body = json.dumps(health or {"status": "healthy", "commit": "abc123"}).encode()
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = _reply

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}", methods


def run(tmp_path, live_spec, capsys):
    local = tmp_path / "local.json"
    local.write_text(json.dumps(LOCAL))
    server, url, methods = serve(live_spec)
    try:
        code = drift.main(["--base-url", url, "--local-openapi", str(local)])
    finally:
        server.shutdown()
    return code, capsys.readouterr().out, methods


def test_match_exits_zero(tmp_path, capsys):
    code, out, methods = run(tmp_path, LOCAL, capsys)
    assert code == 0 and "OK: 3 operations" in out and "abc123" in out
    assert set(methods) == {"GET"}


def test_missing_and_extra_exit_one(tmp_path, capsys):
    live = {"paths": {"/health": {"get": {}}, "/old": {"get": {}}}}
    code, out, methods = run(tmp_path, live, capsys)
    assert code == 1
    assert "MISSING on live: GET /a" in out and "MISSING on live: POST /a" in out
    assert "EXTRA on live:   GET /old" in out
    assert set(methods) == {"GET"}


def test_unreachable_exits_two(tmp_path, capsys):
    local = tmp_path / "local.json"
    local.write_text(json.dumps(LOCAL))
    assert drift.main(["--base-url", "http://127.0.0.1:9", "--local-openapi", str(local)]) == 2


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "HEAD", "PATCH"])
def test_non_get_refused(method):
    with pytest.raises(ValueError):
        drift.request("http://127.0.0.1:1/x", method)


def test_real_app_spec_has_operations():
    sys_ops = drift.operations(drift.local_spec(None))
    assert "GET /health" in sys_ops
