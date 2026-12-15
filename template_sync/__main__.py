import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__, assemble_mode, check, log, update
from .config import Config
from .errors import SyncError
from .gitea import Gitea
from .proc import git_version

MODES = {"assemble": assemble_mode.run, "update": update.run, "check": check.run}
LOCAL = ("localhost", "127.0.0.1", "::1")


def main() -> int:
    outputs = None
    try:
        config = Config.from_env(os.environ)
        log.mask(*config.secrets)
        outputs = _open_outputs(os.environ.get("GITHUB_OUTPUT"))
        os.environ.update(config.git_env(os.environ))
        _describe(config, os.environ)
        _warn_about_http(config)
        api = Gitea(config.server, config.repository, config.token)
        with tempfile.TemporaryDirectory() as tmp:
            result = MODES[config.mode](config, api, Path(tmp))
        log.info(f"done: changed={str(result.changed).lower()} pr-number={result.pr_number or '-'}")
        if outputs:
            outputs.write(f"changed={str(result.changed).lower()}\npr-number={result.pr_number or ''}\n")
    except SyncError as error:
        log.error(str(error))
        return 1
    except Exception as error:  # a bug: say where, but print no traceback, it may quote data
        log.error(f"internal error: {type(error).__name__}")
        return 2
    finally:
        if outputs:
            outputs.close()
    return 0


def _open_outputs(path: str | None):
    """Opened first, so a file that cannot be written is reported before a pull request is created."""
    if not path:
        return None
    try:
        return open(path, "a", encoding="utf-8")
    except OSError as error:
        raise SyncError(f"cannot open {path} for the step outputs: {error.strerror}") from None


def _describe(config: Config, env) -> None:
    """What this run is made of, for the log. Never the token or any other value of an input we do not know."""
    revision = env.get("REVISION", "unknown")[:12]
    log.info(f"version {__version__} (revision {revision}), python {sys.version.split()[0]}, {git_version()}")
    log.info(f"mode={config.mode} server={config.server} repository={config.repository} ref={config.ref or '-'}")
    log.info(f"source={config.source}@{config.source_ref} name={config.name or '-'} "
             f"base-branch={config.base_branch or '(default)'} pr-branch={config.pr_branch}")
    log.info(f"committer={config.bot_name} <{config.bot_email}>"
             f"{'' if config.committer_name and config.committer_email else ' (default, set committer_name and committer_email to change)'}")
    log.info(f"automerge={config.automerge} dry-run={config.dry_run} on-conflict={config.on_conflict}")
    log.info("inputs received: " + ", ".join(sorted(k.removeprefix("INPUT_").lower() for k in env if k.startswith("INPUT_"))))


def _warn_about_http(config: Config) -> None:
    parts = urlsplit(config.server)
    if parts.scheme == "http" and parts.hostname not in LOCAL:
        log.warning("the server URL is plain http: the token travels unencrypted")


def _linger(env) -> None:
    """The runner reads the output of a container that is gone in a moment: keep it alive a little longer."""
    try:
        seconds = min(max(float(env.get("EXIT_DELAY", "0")), 0), 60)
    except ValueError:
        return
    sys.stdout.flush()
    sys.stderr.flush()
    time.sleep(seconds)


if __name__ == "__main__":
    code = main()
    _linger(os.environ)
    sys.exit(code)
