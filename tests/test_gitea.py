import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from template_sync.errors import SyncError
from template_sync.gitea import Gitea


@pytest.fixture
def server():
    seen, routes = [], {}

    class Handler(BaseHTTPRequestHandler):
        def handle_any(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            seen.append((self.command, self.path, self.headers["Authorization"], body))
            status, payload = routes.get((self.command, self.path), (404, {"message": "nope"}))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_PUT = handle_any

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Gitea(f"http://127.0.0.1:{httpd.server_port}", "o/r", "tok"), routes, seen
    httpd.shutdown()


BASE = "/api/v1/repos/o/r"


def test_create_pull_sends_token_and_fields(server):
    api, routes, seen = server
    routes["POST", f"{BASE}/pulls"] = (201, {"number": 7})
    assert api.create_pull("main", "b", "t", "x", [3], []) == 7
    method, path, auth, body = seen[0]
    assert auth == "token tok"
    assert body == {"base": "main", "head": "b", "title": "t", "body": "x", "labels": [3]}


def test_open_pulls_reads_all_pages(server):
    api, routes, _ = server
    query = f"{BASE}/pulls?state=open&base_branch=main&limit=50&page="
    routes["GET", query + "1"] = (200, [{"number": 1}])
    routes["GET", query + "2"] = (200, [])
    assert api.open_pulls("main") == [{"number": 1}]


def test_label_ids_finds_org_labels_and_creates_missing(server):
    api, routes, seen = server
    routes["GET", f"{BASE}/labels?limit=50&page=1"] = (200, [{"id": 1, "name": "a"}])
    routes["GET", f"{BASE}/labels?limit=50&page=2"] = (200, [])
    routes["GET", "/api/v1/orgs/o/labels?limit=50&page=1"] = (200, [{"id": 2, "name": "b"}])
    routes["GET", "/api/v1/orgs/o/labels?limit=50&page=2"] = (200, [])
    routes["POST", f"{BASE}/labels"] = (201, {"id": 3})
    assert api.label_ids(["a", "b", "c"]) == [1, 2, 3]


def test_automerge_body(server):
    api, routes, seen = server
    routes["POST", f"{BASE}/pulls/7/merge"] = (200, {})
    api.automerge(7, "squash")
    assert seen[0][3] == {"do": "squash", "merge_when_checks_succeed": True, "delete_branch_after_merge": True}


def test_error_names_the_request(server):
    api, _, _ = server
    with pytest.raises(SyncError, match="404.*nope"):
        api.repo_info()
