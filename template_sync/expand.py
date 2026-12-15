"""The variables Gitea puts into a repository made with the "from template" button.

The service repository holds files with $REPO_NAME and friends already replaced. To merge the
template into it, the base and the new template have to be replaced the same way, or every such
line is a conflict. This is the algorithm of Gitea (modules/repository/generate.go): os.Expand over the
files that match a glob of .gitea/template, and an unknown name is replaced by itself without the
dollar, so "${{ env.X }}" becomes "{ env.X }". Write "$${{ env.X }}" in a template to keep it.
"""
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import log
from .errors import SyncError
from .fsutil import iter_files, safe_file

CONFIG = ".gitea/template"
MAX_FILE_BYTES = 8 << 20
MAX_CONFIG_BYTES = 64 << 10
MAX_PATTERNS = 200
MAX_PATTERN_LENGTH = 256
_SPECIAL = frozenset("*#$@!?-0123456789")
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


@dataclass(frozen=True)
class RepoFacts:
    owner: str
    name: str
    description: str = ""
    link: str = ""
    https_url: str = ""
    ssh_url: str = ""

    @classmethod
    def build(cls, full_name: str, server: str, info: dict | None = None) -> "RepoFacts":
        """From the API answer; whatever it lacks is taken from the name and the server."""
        owner, _, name = full_name.partition("/")
        info = info or {}

        def text(key: str, default: str = "") -> str:
            value = info.get(key)
            return value if isinstance(value, str) and value else default

        link = urlsplit(text("html_url")).path or f"/{full_name}"
        return cls(owner=owner, name=name, description=text("description"), link=link,
                   https_url=text("clone_url", f"{server}/{full_name}.git"), ssh_url=text("ssh_url"))


def variables(repo: RepoFacts, template: RepoFacts) -> dict[str, str]:
    """REPO_* describes the new repository, TEMPLATE_* the template it came from."""
    values = {}
    for prefix, facts in (("REPO", repo), ("TEMPLATE", template)):
        for key, value in (("NAME", facts.name), ("DESCRIPTION", facts.description), ("OWNER", facts.owner),
                           ("LINK", facts.link), ("HTTPS_URL", facts.https_url), ("SSH_URL", facts.ssh_url)):
            name = f"{prefix}_{key}"
            values[name] = value
            values[f"{name}_LOWER"] = value.lower()
            values[f"{name}_UPPER"] = value.upper()
            values[f"{name}_TITLE"] = _title(value)
    return values


def _title(value: str) -> str:
    return re.sub(r"[^\W\d_]+", lambda word: word[0].capitalize(), value)


def expand(text: str, values: dict[str, str]) -> str:
    """Go's os.Expand with the mapping of Gitea: a name that is not a variable stands for itself."""
    out: list[str] = []
    start = 0
    index = 0
    while index < len(text):
        if text[index] == "$" and index + 1 < len(text):
            out.append(text[start:index])
            name, width = _shell_name(text[index + 1:])
            if name == "" and width > 0:
                pass  # invalid syntax: the characters are dropped
            elif name == "":
                out.append("$")
            else:
                out.append(values.get(name, name))
            index += width
            start = index + 1
        index += 1
    return "".join(out) + text[start:]


def _shell_name(text: str) -> tuple[str, int]:
    if text[0] == "{":
        if len(text) > 2 and text[1] in _SPECIAL and text[2] == "}":
            return text[1], 3
        close = text.find("}", 1)
        if close == -1:
            return "", 1
        if close == 1:
            return "", 2
        return text[1:close], close + 1
    if text[0] in _SPECIAL:
        return text[0], 1
    width = 0
    while width < len(text) and text[width] in _NAME_CHARS:
        width += 1
    return text[:width], width


def _glob(pattern: str) -> re.Pattern:
    """gobwas/glob with '/' as the separator: * ? [a-z] [!a] {a,b} and ** across directories."""
    out: list[str] = []
    depth = 0
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*" and pattern[index:index + 2] == "**":
            out.append(".*")
            index += 1
        elif char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            close = pattern.find("]", index + 2)
            if close == -1:
                raise SyncError(f"{CONFIG}: unclosed '[' in {pattern!r}")
            body = pattern[index + 1:close]
            negate = body.startswith("!")
            body = body[1:] if negate else body
            out.append("[" + ("^" if negate else "") + body.replace("\\", "\\\\") + "]")
            index = close
        elif char == "{":
            depth += 1
            out.append("(?:")
        elif char == "}" and depth:
            depth -= 1
            out.append(")")
        elif char == "," and depth:
            out.append("|")
        elif char == "\\" and index + 1 < len(pattern):
            index += 1
            out.append(re.escape(pattern[index]))
        else:
            out.append(re.escape(char))
        index += 1
    if depth:
        raise SyncError(f"{CONFIG}: unclosed '{{' in {pattern!r}")
    return re.compile("".join(out))


def patterns(root: Path) -> list[re.Pattern]:
    """The globs of root/.gitea/template; none when the file is missing."""
    path = root / CONFIG
    if not path.exists() and not path.is_symlink():
        return []
    safe_file(path, root, CONFIG)
    if path.stat().st_size > MAX_CONFIG_BYTES:
        raise SyncError(f"{CONFIG} is larger than {MAX_CONFIG_BYTES} bytes")
    lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > MAX_PATTERNS or any(len(line) > MAX_PATTERN_LENGTH for line in lines):
        raise SyncError(f"{CONFIG}: more than {MAX_PATTERNS} patterns or a pattern longer than {MAX_PATTERN_LENGTH}")
    try:
        return [_glob(line) for line in lines]
    except re.error:
        raise SyncError(f"{CONFIG}: a pattern is not valid") from None


def expand_tree(root: Path, values: dict[str, str]) -> list[str]:
    """Replace the variables in the files of root that .gitea/template lists. Returns the changed paths."""
    matchers = patterns(root)
    if not matchers:
        return []
    changed = []
    for path in iter_files(root):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not any(m.fullmatch(rel) for m in matchers):
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            log.warning(f"{rel}: larger than {MAX_FILE_BYTES} bytes, variables are not replaced")
            continue
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "\0" in text:
            continue
        result = expand(text, values)
        if result != text:
            path.write_bytes(result.encode("utf-8"))
            changed.append(rel)
    return changed
