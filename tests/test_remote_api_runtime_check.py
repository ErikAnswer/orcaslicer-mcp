"""The #2669 block of scripts/remote-api-runtime-check.py run against a fake Remote API, no OrcaSlicer needed."""
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "remote-api-runtime-check.py"
PLATE_AT_START = [{"id": 1, "name": "bracket"}, {"id": 2, "name": "lid"}]
PLATE_BACK = "plate back as it was at the start"


class FakeRemoteApi:
    def __init__(self, plate_readable=True, cube_loads=True):
        self.plate_readable = plate_readable
        self.cube_loads = cube_loads
        self.objects = [dict(o) for o in PLATE_AT_START]
        self.requests = []
        self._next_id = 10
        self._lock = threading.Lock()

    def answer(self, method, path, body):
        with self._lock:
            self.requests.append((method, path, body))
            if method == "GET" and path == "/api/v1/objects":
                return self._objects()
            if method == "POST" and path == "/api/v1/model":
                return self._load(body)
            if method == "DELETE" and path.startswith("/api/v1/objects/"):
                return self._delete(int(path.rsplit("/", 1)[1]))
            return 404, {"error": "not_found"}

    def _objects(self):
        if not self.plate_readable:
            return 500, {"error": "plate_busy"}
        return 200, {"objects": list(self.objects)}

    def _load(self, body):
        if "parts" in body:
            flat = [p for p in body["parts"] if p.endswith("flat.stl")]
            return 422, {"error": "load_failed", "files_without_parts": flat,
                         "errors": ["flat.stl: the only object has zero volume"]}
        if not self.cube_loads:
            return 500, {"error": "load_failed"}
        self._next_id += 1
        self.objects.append({"id": self._next_id, "name": "cube"})
        return 200, {"objects": [self._next_id]}

    def _delete(self, object_id):
        self.objects = [o for o in self.objects if o["id"] != object_id]
        return 200, {}

    def posted_parts(self):
        return [body for method, _, body in self.requests if method == "POST" and "parts" in body]

    def writes(self):
        return [(method, path) for method, path, _ in self.requests if method != "GET"]


def serve(api):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, payload = api.answer(self.command, self.path, body)
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_DELETE = _reply

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def network_down_from_second_parts_load(runtime_check, monkeypatch, stays_down):
    real_urlopen = runtime_check.urllib.request.urlopen
    state = {"parts_loads": 0, "down": False}

    def urlopen(req, *args, **kwargs):
        if state["down"]:
            raise urllib.error.URLError("network is unreachable")
        if req.get_method() == "POST" and b'"parts"' in (req.data or b""):
            state["parts_loads"] += 1
            if state["parts_loads"] == 2:
                state["down"] = stays_down
                raise urllib.error.URLError("connection reset mid-load")
        return real_urlopen(req, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


@pytest.fixture
def runtime_check(monkeypatch):
    monkeypatch.delenv("ORCA_FIXTURES_URL", raising=False)
    monkeypatch.delenv("ORCA_FIXTURES_DIR", raising=False)
    spec = importlib.util.spec_from_file_location("remote_api_runtime_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.TOKEN = "test-token"
    return module


@pytest.fixture
def run_block(runtime_check):
    servers = []

    def run(api):
        server = serve(api)
        servers.append(server)
        runtime_check.BASE = "http://127.0.0.1:%d" % server.server_address[1]
        runtime_check.check_parts_refuse_zero_volume_file()
        return {name: ok for name, ok, _ in runtime_check.results}

    yield run
    for server in servers:
        server.shutdown()
        server.server_close()


def details(runtime_check, name):
    return [detail for check_name, _, detail in runtime_check.results if check_name == name]


def test_a_healthy_run_passes_every_check_and_leaves_the_plate_as_it_was(runtime_check, run_block):
    api = FakeRemoteApi()

    checks = run_block(api)

    assert all(checks.values()), [name for name, ok in checks.items() if not ok]
    assert len(api.posted_parts()) == 2
    assert api.objects == PLATE_AT_START
    assert runtime_check.print_summary() == 0


def test_a_network_failure_mid_cases_still_puts_the_plate_back(runtime_check, run_block, monkeypatch):
    api = FakeRemoteApi()
    network_down_from_second_parts_load(runtime_check, monkeypatch, stays_down=False)

    checks = run_block(api)

    assert checks["parts cases ran to the end"] is False
    assert "URLError" in details(runtime_check, "parts cases ran to the end")[0]
    assert checks[PLATE_BACK] is True
    assert api.objects == PLATE_AT_START


def test_the_summary_still_comes_out_with_a_fail_when_the_network_stays_down_for_the_cleanup(
        runtime_check, run_block, monkeypatch, capsys):
    api = FakeRemoteApi()
    network_down_from_second_parts_load(runtime_check, monkeypatch, stays_down=True)

    checks = run_block(api)
    failed = runtime_check.print_summary()

    assert checks["parts cases ran to the end"] is False
    assert checks[PLATE_BACK] is False
    assert "could not restore it" in details(runtime_check, PLATE_BACK)[0]
    assert failed == 2
    out = capsys.readouterr().out
    assert "=== summary ===" in out
    assert "FAILED: " + PLATE_BACK in out


def test_the_parts_cases_do_not_run_when_the_cube_does_not_load(runtime_check, run_block):
    api = FakeRemoteApi(cube_loads=False)

    checks = run_block(api)

    assert checks["a cube is loaded first so the plate is not empty"] is False
    assert checks["parts cases skipped: they need the cube on the plate"] is False
    assert api.posted_parts() == []
    assert checks[PLATE_BACK] is True
    assert api.objects == PLATE_AT_START


def test_an_unreadable_plate_at_the_start_removes_nothing_and_loads_nothing(runtime_check, run_block):
    api = FakeRemoteApi(plate_readable=False)

    checks = run_block(api)

    assert checks["plate readable at the start"] is False
    assert checks["parts cases skipped: the plate cannot be put back without its starting state"] is False
    assert api.writes() == []
    assert api.objects == PLATE_AT_START


def test_importing_the_script_runs_no_check(runtime_check):
    assert runtime_check.results == []
