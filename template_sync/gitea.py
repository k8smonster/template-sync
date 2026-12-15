"""The few Gitea API calls the action needs (checked against the 1.26.0 swagger)."""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import log
from .errors import ApiError, SyncError

LABEL_COLOR = "#0e8a16"
TIMEOUT = 60
MAX_RESPONSE_BYTES = 16 << 20
PAGE_SIZE = 50
MAX_PAGES = 200


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The API never redirects. Following one could replay a request with a body somewhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"unexpected redirect to {newurl}", headers, fp)


class Gitea:
    def __init__(self, server: str, repo: str, token: str):
        self.api = server.rstrip("/") + "/api/v1"
        self.owner = repo.split("/")[0]
        self.repo_path = f"/repos/{repo}"
        self._token = token
        self._opener = urllib.request.build_opener(
            _NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def __repr__(self) -> str:
        return f"Gitea({self.api!r})"

    def _request(self, method: str, path: str, body=None):
        request = urllib.request.Request(self.api + path, method=method,
                                         data=None if body is None else json.dumps(body).encode())
        request.add_unredirected_header("Authorization", f"token {self._token}")
        request.add_header("Accept", "application/json")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            detail = error.read(500).decode(errors="replace")
            raise ApiError(error.code, f"Gitea API {method} {path}: {error.code} {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise SyncError(f"Gitea API {method} {path}: {reason}") from None
        if len(data) > MAX_RESPONSE_BYTES:
            raise SyncError(f"Gitea API {method} {path}: response is too large")
        if not data.strip():
            return None
        try:
            return json.loads(data)
        except ValueError:
            raise SyncError(f"Gitea API {method} {path}: the answer is not JSON") from None

    def _all(self, path: str) -> list:
        items: list = []
        separator = "&" if "?" in path else "?"
        for page in range(1, MAX_PAGES + 1):
            batch = self._request("GET", f"{path}{separator}limit={PAGE_SIZE}&page={page}")
            if not batch:
                return items
            if not isinstance(batch, list):
                raise SyncError(f"Gitea API GET {path}: expected a list")
            items += batch
        raise SyncError(f"Gitea API GET {path}: more than {MAX_PAGES} pages, giving up")

    def repo_info(self) -> dict:
        return self._request("GET", self.repo_path)

    def repo_info_of(self, repo: str) -> dict:
        """Another repository on the same server: the one a template was made from."""
        return self._request("GET", f"/repos/{repo}")

    def _pulls(self, state: str, base: str) -> list:
        query = urllib.parse.urlencode({"state": state, "base_branch": base})
        return self._all(f"{self.repo_path}/pulls?{query}")

    def open_pulls(self, base: str) -> list:
        return self._pulls("open", base)

    def closed_pulls(self, base: str) -> list:
        return self._pulls("closed", base)

    def create_pull(self, base, head, title, body, labels, reviewers) -> int:
        payload = {"base": base, "head": head, "title": title, "body": body, "labels": labels}
        if reviewers:
            payload["reviewers"] = reviewers
        return self._request("POST", f"{self.repo_path}/pulls", payload)["number"]

    def update_pull(self, number: int, **fields) -> None:
        self._request("PATCH", f"{self.repo_path}/pulls/{int(number)}", fields)

    def label_ids(self, names: list[str]) -> list[int]:
        known = {label["name"]: label["id"] for label in self._all(f"{self.repo_path}/labels")}
        try:
            for label in self._all(f"/orgs/{self.owner}/labels"):
                known.setdefault(label["name"], label["id"])
        except ApiError as error:
            if error.status != 404:  # the owner is a user, not an organisation
                log.warning(f"cannot read organisation labels: {error}")
        for name in names:
            if name not in known:
                known[name] = self._request("POST", f"{self.repo_path}/labels",
                                            {"name": name, "color": LABEL_COLOR})["id"]
        return [known[name] for name in names]

    def set_labels(self, number: int, ids: list[int]) -> None:
        self._request("PUT", f"{self.repo_path}/issues/{int(number)}/labels", {"labels": ids})

    def request_reviewers(self, number: int, names: list[str]) -> None:
        self._request("POST", f"{self.repo_path}/pulls/{int(number)}/requested_reviewers", {"reviewers": names})

    def automerge(self, number: int, style: str) -> None:
        self._request("POST", f"{self.repo_path}/pulls/{int(number)}/merge",
                      {"do": style, "merge_when_checks_succeed": True, "delete_branch_after_merge": True})
