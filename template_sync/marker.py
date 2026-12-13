""".template-sync.yml: which version of devops/template a repository was built from.

assemble writes it into template/<name>. The "from template" button copies it into the service
repository, and update uses it to rebuild the exact base of a three-way merge.
"""
import re
from dataclasses import dataclass
from pathlib import Path

from . import validate
from .errors import SyncError
from .fsutil import load_yaml

MARKER = ".template-sync.yml"
_SHA = re.compile(r"[0-9a-f]{40}")
_KEYS = ("source", "name", "sha", "template")


@dataclass(frozen=True)
class Marker:
    source: str    # owner/repo with the layers
    name: str      # template name inside source
    sha: str       # commit of source the template was built from
    template: str  # owner/repo of the built template, where services take updates from

    def render(self) -> str:
        return "# Managed by template-sync, do not edit\n" + "".join(
            f"{key}: {getattr(self, key)}\n" for key in _KEYS)


def write(directory: Path, marker: Marker) -> None:
    (directory / MARKER).write_text(marker.render(), encoding="utf-8")


def read(directory: Path, what: str = MARKER) -> Marker:
    """Raises SyncError for a missing, linked or malformed marker. Every value is checked, none is trusted."""
    path = directory / MARKER
    if path.is_symlink() or not path.is_file():
        raise SyncError(f"{what}: {MARKER} not found, create the repository from a template built by assemble")
    data = load_yaml(path, MARKER)
    if not isinstance(data, dict) or set(data) != set(_KEYS) or not all(isinstance(v, str) for v in data.values()):
        raise SyncError(f"{MARKER} must hold exactly: {', '.join(_KEYS)}")
    if not validate.NAME.fullmatch(data["name"]):
        raise SyncError(f"{MARKER}: invalid name")
    if not _SHA.fullmatch(data["sha"]):
        raise SyncError(f"{MARKER}: sha must be a full lowercase commit hash")
    return Marker(validate.repository(data["source"], f"{MARKER} source"), data["name"], data["sha"],
                  validate.repository(data["template"], f"{MARKER} template"))


def read_optional(directory: Path) -> Marker | None:
    try:
        return read(directory)
    except SyncError:
        return None
