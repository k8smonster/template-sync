"""Child processes: git. No shell, no stdin, always a timeout."""
import subprocess
from pathlib import Path

from .errors import SyncError

GIT_TIMEOUT = 600


def run(command: list[str], cwd: Path, timeout: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL, timeout=timeout, env=env, check=False)
    except subprocess.TimeoutExpired:
        raise SyncError(f"{command[0]} timed out after {timeout}s") from None
    except OSError as error:
        raise SyncError(f"cannot run {command[0]}: {error.strerror}") from None


def _subcommand(args: tuple[str, ...]) -> str:
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "-c":
            skip = True
        elif not arg.startswith("-"):
            return arg
    return "?"


def git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = run(["git", *args], cwd, GIT_TIMEOUT, env)
    if result.returncode:
        raise SyncError(f"git {_subcommand(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def git_version() -> str:
    try:
        return run(["git", "--version"], Path("."), 10).stdout.strip() or "git: unknown"
    except SyncError:
        return "git: unavailable"


def git_ok(cwd: Path, *args: str) -> bool:
    """Exit status of a git query as a boolean, for commands like 'diff --quiet'."""
    return run(["git", *args], cwd, GIT_TIMEOUT).returncode == 0
