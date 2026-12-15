"""Bring a repository created from template/<name> up to date with that template."""
from pathlib import Path

from . import expand, log, marker, trees
from .assemble import assemble
from .common import clone_target, fetch, publish_options, repo_url
from .config import Config
from .errors import SyncError
from .fsutil import check_symlinks
from .gitops import Result, follow_up, has_human_work, open_pull, publish
from .proc import git


def run(config: Config, api, tmp: Path) -> Result:
    work = tmp / "work"
    clone_target(config, work)
    current = marker.read(work, config.repository)
    source = repo_url(config, current.template)

    # Pin the template: what is checked below is exactly what gets merged, even if the branch moves
    commit = fetch(source, config.template_ref, tmp / "template")
    check_symlinks(tmp / "template")
    latest = marker.read(tmp / "template", current.template)

    base = git(work, "symbolic-ref", "--short", "HEAD")
    branch = config.pr_branch.replace("{sha}", commit[:7])
    git(work, "check-ref-format", f"refs/heads/{branch}")
    title = "chore(template): update from template to {sha}"
    body = f"Merge `{current.template}` at `{{sha}}` (built from `{latest.source}` at `{latest.sha[:7]}`)."
    options = publish_options(config, title, body)

    # People worked in the branch of the pull request: add the new template on top of their work
    number = open_pull(api, base, branch)
    if number is not None and has_human_work(work, api, base, branch, options.bot_email):
        log.info(f"pull request #{number} has commits of people, the new template goes on top of them")
        git(work, "fetch", "-q", "origin", f"refs/heads/{branch}")
        git(work, "checkout", "-q", "-B", branch, "FETCH_HEAD")
        current = marker.read(work, config.repository)  # what the branch holds, not the base branch
        conflicts = _merge(config, api, tmp, work, current, latest)
        _fail_on(conflicts, config)
        _mark_conflicts(options, conflicts)
        return follow_up(work, api, options, commit[:7], branch, number, conflicts)

    conflicts = _merge(config, api, tmp, work, current, latest)
    _fail_on(conflicts, config)
    _mark_conflicts(options, conflicts)
    return publish(work, api, options, commit[:7])


def _merge(config: Config, api, tmp: Path, work: Path, current: marker.Marker, latest: marker.Marker) -> list[str]:
    """Merge the template in tmp/template into work. current is the version work already holds."""
    if latest.sha == current.sha:
        log.echo(f"already built from {current.source}@{current.sha[:7]}")
        return []
    # The base: the template as it was when this repository took it. Same layers, same commit.
    fetch(repo_url(config, current.source), current.sha, tmp / "base-source")
    assemble(tmp / "base-source", current.name, tmp / "base")
    check_symlinks(tmp / "base")
    marker.write(tmp / "base", current)
    # The repository was made by Gitea, which replaced $REPO_NAME and the like: do the same here
    values = _variables(config, api, current)
    for root in (tmp / "base", tmp / "template"):
        for rel in expand.expand_tree(root, values):
            log.info(f"variables replaced in {_plain(rel)} ({root.name})")
    return trees.merge_into_worktree(work, trees.tree_of(work, tmp / "base"), trees.tree_of(work, tmp / "template"))


def _fail_on(conflicts: list[str], config: Config) -> None:
    if conflicts and config.on_conflict == "fail":
        raise SyncError(f"merge conflicts in: {', '.join(map(_plain, conflicts))}")


def _mark_conflicts(options, conflicts: list[str]) -> None:
    if not conflicts:
        return
    listed = "\n".join(f"- `{_plain(name)}`" for name in conflicts)
    options.body += f"\n\n**Resolve the conflicts before merging:**\n{listed}"
    options.title = f"WIP: {options.title}"  # Gitea refuses to merge a pull request with this prefix
    if options.automerge:
        log.warning("conflicts found, automerge is disabled for this pull request")
        options.automerge = False


def _variables(config: Config, api, current: marker.Marker) -> dict[str, str]:
    def facts(full_name: str, load) -> expand.RepoFacts:
        try:
            info = load()
        except SyncError as error:
            log.warning(f"cannot read {full_name}, its description and links stay empty: {error}")
            info = None
        return expand.RepoFacts.build(full_name, config.server, info)

    return expand.variables(facts(config.repository, api.repo_info),
                            facts(current.template, lambda: api.repo_info_of(current.template)))


def _plain(name: str) -> str:
    """A file name that is safe inside inline code in Markdown and in a log line."""
    return "".join(char if char.isprintable() and char not in "`<>[]|" else "?" for char in name)
