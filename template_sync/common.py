"""Steps shared by the modes."""
from pathlib import Path

from . import validate
from .config import Config
from .gitops import PublishOptions
from .proc import git


def repo_url(config: Config, repo: str) -> str:
    return f"{config.server}/{validate.repository(repo, 'repository')}.git"


def clone_target(config: Config, work: Path) -> None:
    branch = ["--branch", config.base_branch] if config.base_branch else []
    git(work.parent, "clone", "-q", *branch, "--", repo_url(config, config.repository), str(work))


def fetch(url: str, ref: str, path: Path) -> str:
    """Shallow checkout of a branch, tag or full ref. Returns the full commit hash."""
    validate.ref(ref, "ref")
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "fetch", "-q", "--depth", "1", "--no-tags", "--", url, ref)
    git(path, "checkout", "-q", "--detach", "FETCH_HEAD")
    return validate.commit_hash(git(path, "rev-parse", "HEAD"))


def publish_options(config: Config, title: str, body: str) -> PublishOptions:
    return PublishOptions(
        bot_email=config.bot_email, bot_name=config.bot_name, title=config.pr_title or title, body=config.pr_body or body,
        commit_message=config.commit_message, pr_branch=config.pr_branch, labels=config.labels,
        reviewers=config.reviewers, assignees=config.assignees, automerge=config.automerge,
        dry_run=config.dry_run)
