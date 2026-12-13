import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from . import assemble_mode, check, log, update
from .config import Config
from .errors import SyncError
from .gitea import Gitea

MODES = {"assemble": assemble_mode.run, "update": update.run, "check": check.run}
LOCAL = ("localhost", "127.0.0.1", "::1")


def main() -> int:
    outputs = None
    try:
        config = Config.from_env(os.environ)
        log.mask(*config.secrets)
        outputs = _open_outputs(os.environ.get("GITHUB_OUTPUT"))
        os.environ.update(config.git_env(os.environ))
        _warn_about_http(config)
        api = Gitea(config.server, config.repository, config.token)
        with tempfile.TemporaryDirectory() as tmp:
            result = MODES[config.mode](config, api, Path(tmp))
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


def _warn_about_http(config: Config) -> None:
    parts = urlsplit(config.server)
    if parts.scheme == "http" and parts.hostname not in LOCAL:
        log.warning("the server URL is plain http: the token travels unencrypted")


if __name__ == "__main__":
    sys.exit(main())
