import shutil
from pathlib import Path

from . import marker, trees
from .assemble import assemble
from .common import clone_target, fetch, publish_options, repo_url
from .config import Config
from .errors import SyncError
from .gitops import Result, publish


def run(config: Config, api, tmp: Path) -> Result:
    if config.source.lower() == config.repository.lower():
        raise SyncError("assemble replaces the repository content and cannot run inside the source repository")
    commit = fetch(repo_url(config, config.source), config.source_ref, tmp / "source")
    assemble(tmp / "source", config.name, tmp / "out")
    work = tmp / "work"
    clone_target(config, work)
    _write_marker(config, work, tmp / "out", commit)
    for item in work.iterdir():
        if item.name == ".git":
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()
    shutil.copytree(tmp / "out", work, symlinks=True, dirs_exist_ok=True)
    options = publish_options(
        config, f"chore(template): sync {config.name} with {config.source}@{{sha}}",
        f"Assembled from `{config.source}` at `{{sha}}`. Edit the layers there, not this repository.")
    return publish(work, api, options, commit[:7])


def _write_marker(config: Config, work: Path, out: Path, commit: str) -> None:
    """A new source commit that changes nothing here must not change the template repository.

    So the old marker stays while the files are the same: its commit still builds exactly these files.
    """
    fresh = marker.Marker(config.source, config.name, commit, config.repository)
    old = marker.read_optional(work)
    same_files = trees.tree_of(work, work, exclude=marker.MARKER) == trees.tree_of(work, out)
    keep = old is not None and (old.source, old.name, old.template) == (fresh.source, fresh.name, fresh.template)
    marker.write(out, old if keep and same_files else fresh)
