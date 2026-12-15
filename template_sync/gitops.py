"""Turn the changes in a clone into one pull request."""
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import log
from .errors import SyncError
from .proc import git, git_ok

__all__ = ["PublishOptions", "Result", "git", "publish"]


@dataclass
class PublishOptions:
    bot_email: str
    title: str
    body: str
    commit_message: str = "chore(template): sync with template"
    pr_branch: str = "template-sync"
    labels: list[str] = field(default_factory=list)
    reviewers: list[str] = field(default_factory=list)
    assignees: list[str] = field(default_factory=list)
    automerge: bool = False
    dry_run: bool = False
    bot_name: str = "template-sync"


@dataclass
class Result:
    changed: bool
    pr_number: int | None = None


def publish(work: Path, api, opts: PublishOptions, sha: str) -> Result:
    """work is a clone with the base branch checked out and the new content uncommitted.

    sha is a hex commit hash: it is pasted into the branch name, the title and the body.
    """
    if not re.fullmatch(r"[0-9a-f]{3,64}", sha):
        raise SyncError(f"not a commit hash: {sha!r}")
    base = git(work, "symbolic-ref", "--short", "HEAD")
    branch = opts.pr_branch.replace("{sha}", sha)
    info = api.repo_info()
    git(work, "check-ref-format", f"refs/heads/{branch}")
    if branch in (base, info["default_branch"]):
        raise SyncError(f"pr-branch '{branch}' is the base or default branch, refusing to overwrite it")

    # -f: a .gitignore coming from a layer must not drop files of the template
    git(work, "add", "-A", "-f")
    changed = not git_ok(work, "diff", "--cached", "--quiet")
    pulls = [p for p in api.open_pulls(base) if _is_ours(p, info.get("full_name"))]
    number = next((p["number"] for p in pulls if p["head"]["ref"] == branch), None)
    pattern = re.compile(re.escape(opts.pr_branch).replace(re.escape("{sha}"), "[0-9a-f]+"))
    ours = [p for p in pulls if pattern.fullmatch(p["head"]["ref"])]

    if opts.dry_run:
        log.echo(git(work, "diff", "--cached", "--stat") if changed else "dry-run: no changes")
        return Result(changed)

    remote = _remote_sha(work, branch)
    if not changed:
        _close(work, api, ours, base, opts.bot_email)
        return Result(False)
    if remote and _human_commits(work, branch, opts.bot_email) and not _merged(api, base, branch, remote, info):
        log.warning(f"'{branch}' has commits that are not from the bot, leaving it untouched")
        return Result(False, number)

    tree = git(work, "write-tree")
    if not (remote and git(work, "rev-parse", f"{remote}^{{tree}}") == tree):
        log.echo(f"committing as {opts.bot_name} <{opts.bot_email}>")
        git(work, "-c", f"user.name={opts.bot_name}", "-c", f"user.email={opts.bot_email}",
            "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", opts.commit_message)
        git(work, "push", "-q", f"--force-with-lease=refs/heads/{branch}:{remote}",
            "origin", f"HEAD:refs/heads/{branch}")

    title, body = (text.replace("{sha}", sha) for text in (opts.title, opts.body))
    labels = api.label_ids(opts.labels) if opts.labels else []
    if number is None:
        number = api.create_pull(base, branch, title, body, labels, [])
        if opts.reviewers:
            _optional("request reviewers", api.request_reviewers, number, opts.reviewers)
    else:
        api.update_pull(number, title=title, body=body)
        if labels:
            api.set_labels(number, labels)
    if opts.assignees:
        _optional("set assignees", api.update_pull, number, assignees=opts.assignees)
    _close(work, api, [p for p in ours if p["number"] != number], base, opts.bot_email)
    if opts.automerge:
        _optional("enable automerge", api.automerge, number, info.get("default_merge_style") or "merge")
    return Result(True, number)


def _is_ours(pull: dict, full_name: str | None) -> bool:
    """A pull request whose branch lives in this repository, not in a fork with the same branch name."""
    if not full_name:
        return True
    repo = (pull["head"].get("repo") or {}).get("full_name") or ""
    return repo.lower() == full_name.lower()


def _optional(what, call, *args, **kwargs) -> None:
    try:
        call(*args, **kwargs)
    except SyncError as error:
        log.warning(f"could not {what}: {error}")


def _remote_sha(work: Path, branch: str) -> str:
    line = git(work, "ls-remote", "origin", f"refs/heads/{branch}")
    return line.split()[0] if line else ""


def _human_commits(work: Path, branch: str, bot_email: str) -> bool:
    git(work, "fetch", "-q", "origin", f"refs/heads/{branch}")
    emails = git(work, "log", "--format=%ce", "HEAD..FETCH_HEAD").split()
    return any(email != bot_email for email in emails)


def _merged(api, base: str, branch: str, sha: str, info: dict) -> bool:
    """True when exactly this branch head already went into base through a merged pull request."""
    return any(p["merged"] and p["head"]["ref"] == branch and p["head"]["sha"] == sha
               and _is_ours(p, info.get("full_name"))
               for p in api.closed_pulls(base))


def _close(work: Path, api, pulls: list, base: str, bot_email: str) -> None:
    for pull in pulls:
        branch = pull["head"]["ref"]
        if _remote_sha(work, branch) and not _human_commits(work, branch, bot_email):
            api.update_pull(pull["number"], state="closed")
