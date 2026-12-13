"""Git trees built from plain directories, and a three-way merge of them."""
import os
import tempfile
from pathlib import Path

from .errors import SyncError
from .proc import GIT_TIMEOUT, git, run


def tree_of(repo: Path, directory: Path, exclude: str | None = None) -> str:
    """Tree object (stored in repo) of the files of directory. A throwaway index keeps repo untouched."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(directory),
               "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        # -f: a .gitignore from a layer must not drop files of the template
        git(directory, "add", "-A", "-f", env=env)
        if exclude:
            git(directory, "rm", "-q", "--cached", "--ignore-unmatch", "--", exclude, env=env)
        return git(directory, "write-tree", env=env)


def merge_into_worktree(work: Path, base: str, theirs: str) -> list[str]:
    """Merge tree theirs into HEAD of work with base as the common ancestor; the result replaces the files.

    Returns the conflicted paths. Text conflicts are left in the files as markers.
    """
    base_commit = git(work, "commit-tree", "-m", "base", base)
    theirs_commit = git(work, "commit-tree", "-m", "template", "-p", base_commit, theirs)
    result = run(["git", "merge-tree", "--write-tree", "--name-only", "-z", f"--merge-base={base_commit}",
                  "HEAD", theirs_commit], work, GIT_TIMEOUT)
    if result.returncode not in (0, 1):
        raise SyncError(f"git merge-tree failed: {result.stderr.strip()}")
    tree, *rest = result.stdout.split("\0")
    conflicts = rest[:rest.index("")] if "" in rest else []
    git(work, "read-tree", "--reset", "-u", tree)
    return conflicts
