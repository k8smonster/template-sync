"""Whitelists for every value that ends up in a git command line, a URL or a ref name."""
import re
from urllib.parse import urlsplit

from .errors import SyncError

_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
NAME = re.compile(_SEGMENT)
_REPOSITORY = re.compile(rf"{_SEGMENT}/{_SEGMENT}")
_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./+-]*")
_HEX = re.compile(r"[0-9a-f]{7,64}")


def repository(value: str, what: str) -> str:
    """owner/name as Gitea writes it. No dots-only segments, no '.git' suffix."""
    owner, _, name = value.partition("/")
    if not _REPOSITORY.fullmatch(value) or value.endswith(".git") or ".." in value or {owner, name} & {".", ".."}:
        raise SyncError(f"{what} must look like owner/repository, got {value!r}")
    return value


def ref(value: str, what: str) -> str:
    """A branch, tag, full ref or commit hash. Cannot start with '-' and cannot be a ref-format trick."""
    bad = (not _REF.fullmatch(value) or ".." in value or "//" in value or "/." in value
           or value.endswith(("/", ".", ".lock")) or ".lock/" in value)
    if bad:
        raise SyncError(f"{what} is not a valid branch, tag or commit name: {value!r}")
    return value


def branch_template(value: str, what: str) -> str:
    """A branch name that may contain {sha}."""
    ref(value.replace("{sha}", "0123abc"), what)
    return value


def commit_hash(value: str) -> str:
    """A lowercase hex hash, short or full. Anything else cannot be a commit we resolved ourselves."""
    if not _HEX.fullmatch(value):
        raise SyncError(f"not a commit hash: {value!r}")
    return value


def server_url(value: str) -> str:
    """http(s)://host[:port][/prefix] with no credentials, query or fragment."""
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or "\\" in value
            or any(ord(char) < 33 for char in value)):
        raise SyncError("GITHUB_SERVER_URL must be an http(s) URL without credentials")
    return value.rstrip("/")
