"""Reading untrusted directory trees without following links out of them."""
import os
import stat
from collections.abc import Iterator
from pathlib import Path

import yaml

from .errors import SyncError

MAX_YAML_BYTES = 1 << 20


def inside(path: Path, root: Path) -> bool:
    return path.resolve(strict=False).is_relative_to(root.resolve())


def safe_dir(path: Path, root: Path, what: str) -> Path:
    """A real directory inside root. A symlink anywhere on the way is an error, not a redirect."""
    _no_links(path, root, what)
    if not path.is_dir():
        raise SyncError(f"{what} not found")
    return path


def safe_file(path: Path, root: Path, what: str) -> Path:
    _no_links(path, root, what)
    if not path.is_file():
        raise SyncError(f"{what} not found")
    return path


def _no_links(path: Path, root: Path, what: str) -> None:
    current = path
    while current != root and root in current.parents:
        if current.is_symlink():
            raise SyncError(f"{what} is a symlink, refusing to follow it")
        current = current.parent


def iter_files(root: Path) -> Iterator[Path]:
    """Regular files and symlinks under root, sorted, without .git. Never descends into a symlink."""
    for directory, dirs, files in os.walk(root):
        links = [d for d in dirs if os.path.islink(os.path.join(directory, d))]
        dirs[:] = sorted(d for d in dirs if d != ".git" and d not in links)
        for item in sorted(files + links):
            path = Path(directory) / item
            if item == ".git":
                continue
            mode = path.lstat().st_mode
            if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                raise SyncError(f"{path.relative_to(root).as_posix()}: only regular files and symlinks are allowed")
            yield path


def check_symlink(link: Path, base: Path, rel: str) -> None:
    """A symlink must be relative and must stay inside base (a layer or a whole template)."""
    target = os.readlink(link)
    resolved = os.path.normpath(os.path.join(link.parent, target))
    if os.path.isabs(target) or not Path(resolved).is_relative_to(os.path.normpath(base)):
        raise SyncError(f"{rel}: symlink '{target}' leaves the template, only relative links inside it are allowed")


def check_symlinks(root: Path) -> None:
    """Refuse a tree with a link that points out of it: a link would copy or merge the file it points to."""
    for path in iter_files(root):
        if path.is_symlink():
            check_symlink(path, root, path.relative_to(root).as_posix())


def load_yaml(path: Path, what: str):
    """yaml.safe_load with a size cap. Errors name the file but never quote its content."""
    if path.stat().st_size > MAX_YAML_BYTES:
        raise SyncError(f"{what} is larger than {MAX_YAML_BYTES} bytes")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        problem = getattr(error, "problem", None) or type(error).__name__
        raise SyncError(f"{what} is not valid YAML: {problem}") from None
