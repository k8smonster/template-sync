"""Assemble a template and parse the result. Changes nothing."""
import json
from fnmatch import fnmatch
from pathlib import Path

import yaml

from .assemble import assemble
from .common import fetch, repo_url
from .config import Config
from .errors import SyncError
from .fsutil import check_symlinks
from .gitops import Result

JSON_WITH_COMMENTS = ("tsconfig*.json", "jsconfig*.json", "devcontainer.json")


def run(config: Config, api, tmp: Path) -> Result:
    ref = config.ref if config.source == config.repository and config.ref else config.source_ref
    fetch(repo_url(config, config.source), ref, tmp / "source")
    out = tmp / "out"
    assemble(tmp / "source", config.name, out)
    check_symlinks(out)
    errors = [error for path in sorted(out.rglob("*")) if (error := _lint(out, path))]
    if errors:
        raise SyncError("broken files in the assembled template:\n" + "\n".join(errors))
    print(f"template '{config.name}' is fine")
    return Result(False)


def _lint(root: Path, path: Path) -> str | None:
    relative = path.relative_to(root)
    # a link is never read: its target may be a file of the runner, and a parse error quotes content
    if path.is_symlink() or not path.is_file() or ".git" in relative.parts or _in_helm_templates(root, path):
        return None
    try:
        if path.suffix in (".yml", ".yaml"):
            _check_yaml(path.read_text(encoding="utf-8"))
        elif path.suffix == ".json" and ".vscode" not in relative.parts \
                and not any(fnmatch(path.name, pattern) for pattern in JSON_WITH_COMMENTS):
            json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        return f"{relative}: invalid YAML{where}: {getattr(error, 'problem', None) or 'parse error'}"
    except ValueError as error:
        return f"{relative}: {error}"
    return None


def _in_helm_templates(root, path):
    return any(p.name == "templates" and (p.parent / "Chart.yaml").is_file()
               for p in path.parents if p != root and root in p.parents)


def _unique(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {keys}")
    return dict(pairs)


def _check_yaml(text):
    stack = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    visited = set()
    while stack:
        node = stack.pop()
        if id(node) in visited:
            continue
        visited.add(id(node))
        if isinstance(node, yaml.MappingNode):
            keys = [k.value for k, _ in node.value if isinstance(k, yaml.ScalarNode) and k.value != "<<"]
            if len(keys) != len(set(keys)):
                duplicate = next(k for k in keys if keys.count(k) > 1)
                raise ValueError(f"key '{duplicate}' is defined twice")
            stack += [value for _, value in node.value]
        elif isinstance(node, yaml.SequenceNode):
            stack += node.value
