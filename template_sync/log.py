"""Everything printed for the runner goes through here.

Two rules: a secret never reaches the log, and text from outside (git,
the server, repository files) can never become a workflow command.
"""
_secrets: set[str] = set()


def mask(*values: str) -> None:
    """Register values that must be replaced with *** in everything printed afterwards."""
    _secrets.update(value for value in values if value)


def redact(text: str) -> str:
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def annotate(level: str, message: str) -> None:
    """::error:: or ::warning:: that always stays on one line."""
    text = redact(message).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level}::{text}")


def error(message: str) -> None:
    annotate("error", message)


def warning(message: str) -> None:
    annotate("warning", message)


def info(message: str) -> None:
    """One line of our own diagnostics. The prefix keeps it from ever being read as a workflow command."""
    text = redact(message).replace("\r", " ").replace("\n", " ")
    print(f"template-sync: {text}")


def quote(text: str) -> str:
    """Output of a child process: every line is prefixed, so no line can start with '::'."""
    return "\n".join(f"| {line}" for line in redact(text).splitlines())


def echo(text: str) -> None:
    """Print foreign text, if there is any."""
    if text.strip():
        print(quote(text))
