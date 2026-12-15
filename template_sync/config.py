"""Action inputs (INPUT_*) and the job environment, validated once, here."""
import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import validate
from .errors import SyncError


def _split(value: str) -> list[str]:
    return list(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))


def _flag(value: str, name: str) -> bool:
    if value not in ("true", "false"):
        raise SyncError(f"input '{name}' must be true or false")
    return value == "true"


def _identity(value: str, name: str) -> str:
    if any(char in value for char in "<>\r\n\0"):
        raise SyncError(f"input '{name}' must not contain <, > or line breaks")
    return value


@dataclass(frozen=True)
class Config:
    mode: str
    token: str = field(repr=False)
    server: str
    repository: str
    ref: str
    source: str
    source_ref: str
    name: str
    template_ref: str
    base_branch: str
    pr_branch: str
    pr_title: str
    pr_body: str
    commit_message: str
    labels: list[str]
    reviewers: list[str]
    assignees: list[str]
    on_conflict: str
    automerge: bool
    dry_run: bool
    committer_name: str = ""
    committer_email: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        def get(name: str, default: str = "") -> str:
            # the runner may write the name of an input with a hyphen or with an underscore, take whichever is set
            for key in dict.fromkeys((name.upper(), name.upper().replace("-", "_"), name.upper().replace("_", "-"))):
                if value := env.get(f"INPUT_{key}", "").strip():
                    return value
            return default

        mode, token = get("mode"), get("token")
        if mode not in ("assemble", "update", "check"):
            raise SyncError("input 'mode' must be assemble, update or check")
        if not token:
            raise SyncError("input 'token' is required")
        if not env.get("GITHUB_SERVER_URL") or "/" not in env.get("GITHUB_REPOSITORY", ""):
            raise SyncError("GITHUB_SERVER_URL and GITHUB_REPOSITORY must be set by the runner")
        server = validate.server_url(env["GITHUB_SERVER_URL"].strip())
        repository = validate.repository(env["GITHUB_REPOSITORY"], "GITHUB_REPOSITORY")
        target = get("target")
        if target and mode != "assemble":
            raise SyncError("input 'target' is only for mode assemble")
        if target:
            repository = validate.repository(target, "input 'target'")
        name = get("name", repository.split("/")[1] if mode == "assemble" else "")
        if mode in ("assemble", "check"):
            if not name:
                raise SyncError("input 'name' is required for mode check")
            if not validate.NAME.fullmatch(name):
                raise SyncError(f"invalid template name: {name!r}")
        on_conflict = get("on-conflict", "pr")
        if on_conflict not in ("pr", "fail"):
            raise SyncError("input 'on-conflict' must be pr or fail")
        base_branch = get("base-branch")
        if base_branch:
            validate.ref(base_branch, "input 'base-branch'")
        github_ref = env.get("GITHUB_REF", "")
        return cls(
            mode=mode, token=token, server=server, repository=repository,
            ref=validate.ref(github_ref, "GITHUB_REF") if github_ref else "",
            source=validate.repository(get("source", "devops/template"), "input 'source'"),
            source_ref=validate.ref(get("source-ref", "main"), "input 'source-ref'"), name=name,
            template_ref=validate.ref(get("template-ref", "main"), "input 'template-ref'"),
            base_branch=base_branch,
            pr_branch=validate.branch_template(get("pr-branch", "template-sync"), "input 'pr-branch'"),
            pr_title=get("pr-title"), pr_body=get("pr-body"),
            commit_message=get("commit-message", "chore(template): sync with template"),
            labels=_split(get("labels")), reviewers=_split(get("reviewers")),
            assignees=_split(get("assignees")), on_conflict=on_conflict,
            automerge=_flag(get("automerge", "false"), "automerge"),
            dry_run=_flag(get("dry-run", "false"), "dry-run"),
            committer_name=_identity(get("committer_name"), "committer_name"),
            committer_email=_identity(get("committer_email"), "committer_email"),
        )

    @property
    def bot_name(self) -> str:
        return self.committer_name or "template-sync"

    @property
    def bot_email(self) -> str:
        return self.committer_email or f"template-sync@noreply.{urlsplit(self.server).hostname}"

    @property
    def secrets(self) -> tuple[str, ...]:
        """Every form of the token that could end up in a log line."""
        return self.token, self._basic()

    def _basic(self) -> str:
        return base64.b64encode(f"oauth2:{self.token}".encode()).decode()

    def git_env(self, env: Mapping[str, str]) -> dict[str, str]:
        """Variables for git.

        Only the transport of our server is allowed: no ssh, no file, no ext::. The token goes into
        one in-memory config entry scoped to our server. It is not in a URL, an argument or a file. Credential helpers are off, so nothing stores it.
        """
        try:
            index = int(env.get("GIT_CONFIG_COUNT", "0"))
        except ValueError:
            raise SyncError("GIT_CONFIG_COUNT is not a number") from None
        scheme = urlsplit(self.server).scheme
        entries = [(f"http.{self.server}/.extraheader", f"Authorization: Basic {self._basic()}"),
                   ("credential.helper", ""), ("core.hooksPath", "/dev/null")]
        identity = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                    for what, value in (("NAME", self.bot_name), ("EMAIL", self.bot_email))}
        result = {**identity, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
                  "GIT_ALLOW_PROTOCOL": env.get("GIT_ALLOW_PROTOCOL", scheme),
                  "GIT_CONFIG_COUNT": str(index + len(entries))}
        for offset, (key, value) in enumerate(entries):
            result[f"GIT_CONFIG_KEY_{index + offset}"] = key
            result[f"GIT_CONFIG_VALUE_{index + offset}"] = value
        return result
