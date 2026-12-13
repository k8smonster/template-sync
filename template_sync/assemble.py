"""Build a template repo from the layers listed in template/templates/<name>.yml."""
import os
import shutil
from pathlib import Path

import pathspec

from . import validate
from .errors import SyncError
from .marker import MARKER
from .fsutil import check_symlink, iter_files, load_yaml, safe_dir, safe_file

_ALLOWED_KEYS = {"layers", "overwrite"}


def assemble(source: Path, name: str, out: Path) -> None:
    layers, overwrite = _load_config(source, name)
    replace = pathspec.GitIgnoreSpec.from_lines(overwrite)
    out.mkdir(parents=True)
    for layer in layers:
        root = _layer_root(source, layer)
        for src in iter_files(root):
            rel = src.relative_to(root)
            if rel.as_posix() == MARKER:
                raise SyncError(f"{MARKER} is written by template-sync, remove it from layer '{layer}'")
            if src.is_symlink():
                check_symlink(src, root, rel.as_posix())
            _put(src, out / rel, rel.as_posix(), replace)
    if next(iter_files(out), None) is None:
        raise SyncError(f"template '{name}' assembled to nothing, refusing to empty the repository")


def _layer_root(source: Path, layer: str) -> Path:
    try:
        return safe_dir(source / "template" / "layers" / layer, source, f"layer '{layer}'")
    except SyncError as error:
        raise SyncError(f"{error} (template/layers/{layer})") from None


def _load_config(source: Path, name: str) -> tuple[list[str], list[str]]:
    if not validate.NAME.fullmatch(name):
        raise SyncError(f"invalid template name: {name!r}")
    path = safe_file(source / "template" / "templates" / f"{name}.yml", source,
                     f"template/templates/{name}.yml")
    config = load_yaml(path, f"{name}.yml") or {}
    if not isinstance(config, dict) or set(config) - _ALLOWED_KEYS:
        raise SyncError(f"{name}.yml: only 'layers' and 'overwrite' are allowed")
    layers = config.get("layers")
    overwrite = config.get("overwrite") or []
    if not (isinstance(layers, list) and layers
            and all(isinstance(x, str) and validate.NAME.fullmatch(x) for x in layers)):
        raise SyncError(f"{name}.yml: 'layers' must be a non-empty list of layer names")
    if not (isinstance(overwrite, list) and all(isinstance(x, str) for x in overwrite)):
        raise SyncError(f"{name}.yml: 'overwrite' must be a list of paths")
    return layers, overwrite


def _put(src: Path, dst: Path, rel: str, replace: pathspec.GitIgnoreSpec) -> None:
    for ancestor in list(dst.parents)[:len(Path(rel).parts) - 1]:
        if ancestor.is_symlink() or ancestor.is_file():
            raise SyncError(f"{rel}: '{ancestor.name}' is a file or symlink in an earlier layer")
    dst.parent.mkdir(parents=True, exist_ok=True)
    exists = dst.exists() or dst.is_symlink()
    if exists and dst.is_dir() and not dst.is_symlink():
        raise SyncError(f"{rel}: is a directory in an earlier layer")
    if not exists or replace.match_file(rel):
        if exists:
            dst.unlink()
        shutil.copy2(src, dst, follow_symlinks=False)
        return
    if src.is_symlink() or dst.is_symlink():
        raise SyncError(f"{rel}: symlinks cannot be appended, add the path to 'overwrite'")
    old, new = dst.read_bytes(), src.read_bytes()
    if b"\0" in old or b"\0" in new:
        raise SyncError(f"{rel}: binary file in two layers, add the path to 'overwrite'")
    if old and not old.endswith(b"\n"):
        old += b"\n"
    dst.write_bytes(old + new)
    if os.access(src, os.X_OK):
        dst.chmod(dst.stat().st_mode | 0o111)
