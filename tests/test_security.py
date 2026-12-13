"""Regression tests for the findings of the security audit."""
import base64
import importlib
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from helpers import git
from test_assemble import make, source
from test_gitops import world  # noqa: F401  (fixture)
from test_modes import CI, DEVOPS, env, release, service
from test_modes import world as server_world  # noqa: F401  (fixture)

from template_sync import log, proc, validate
from template_sync.assemble import assemble
from template_sync.common import fetch
from template_sync.config import Config
from template_sync.errors import SyncError
from template_sync.fsutil import check_symlinks, load_yaml
from template_sync.gitea import Gitea


# ---------- validation of inputs ----------

@pytest.mark.parametrize("value", ["--upload-pack=touch x", "-x", "a..b", "a//b", "a/.b", "x.lock", "a b", "a;b",
                                   "a\nb", "a/", "$(id)", "a@{1}", "", "~x", "a:b", "a*"])
def test_ref_rejects_option_and_ref_format_tricks(value):
    with pytest.raises(SyncError):
        validate.ref(value, "ref")


@pytest.mark.parametrize("value", ["main", "release/1.2", "v1.0.0+build", "refs/heads/main", "a" * 40])
def test_ref_accepts_normal_names(value):
    assert validate.ref(value, "ref") == value


@pytest.mark.parametrize("value", ["a", "../x", "a/..", "a/b/c", "a/b.git", "-a/b", "a/-b", "a b/c", "a/b?x",
                                   "a/b#x", "a@h/b", "./x"])
def test_repository_rejects_paths_that_are_not_owner_slash_name(value):
    with pytest.raises(SyncError):
        validate.repository(value, "x")


@pytest.mark.parametrize("value", ["ftp://h", "file:///x", "https://u:p@h", "https://u@h", "https://h?x=1",
                                   "https://h#x", "https://h\\@evil", "h", "ssh://h", "https://h /x"])
def test_server_url_rejects_credentials_and_odd_schemes(value):
    with pytest.raises(SyncError):
        validate.server_url(value)


@pytest.mark.parametrize("name, value", [
    ("INPUT_SOURCE-REF", "--upload-pack=x"), ("INPUT_TEMPLATE-REF", "-c"), ("INPUT_BASE-BRANCH", "-b"),
    ("INPUT_PR-BRANCH", "--force"), ("INPUT_PR-BRANCH", "a..b/{sha}"), ("INPUT_SOURCE", "../x"),
    ("INPUT_SOURCE", "a/b/c"), ("GITHUB_REPOSITORY", "o/../r"), ("GITHUB_REF", "-x"),
    ("GITHUB_SERVER_URL", "https://u:p@git.x"), ("INPUT_NAME", "../x"),
])
def test_config_rejects_dangerous_inputs(name, value):
    extra = {"INPUT_MODE": "assemble"} if name == "INPUT_NAME" else {}
    with pytest.raises(SyncError):
        Config.from_env(env(**{**extra, name: value}))


def test_config_never_prints_the_token():
    config = Config.from_env(env(INPUT_TOKEN="s3cr3t-token"))
    assert "s3cr3t-token" not in repr(config) and "s3cr3t-token" not in str(config)


def test_git_env_keeps_the_token_in_one_scoped_header_and_turns_helpers_off():
    config = Config.from_env(env(INPUT_TOKEN="s3cr3t-token"))
    result = config.git_env({})
    assert [key for key, value in result.items() if "s3cr3t-token" in value] == []
    assert [key for key, value in result.items() if config.secrets[1] in value] == ["GIT_CONFIG_VALUE_0"]
    assert result["GIT_CONFIG_KEY_0"] == "http.https://git.x/.extraheader"
    assert (result["GIT_CONFIG_KEY_1"], result["GIT_CONFIG_VALUE_1"]) == ("credential.helper", "")
    assert result["GIT_ALLOW_PROTOCOL"] == "https" and result["GIT_TERMINAL_PROMPT"] == "0"


def test_git_env_rejects_a_broken_config_count():
    with pytest.raises(SyncError):
        Config.from_env(env()).git_env({"GIT_CONFIG_COUNT": "x"})


# ---------- logging ----------

def test_secrets_are_redacted_and_annotations_stay_on_one_line(capsys):
    log.mask("s3cr3t")
    log.error("bad s3cr3t\n::add-mask::x\r100%")
    assert capsys.readouterr().out == "::error::bad ***%0A::add-mask::x%0D100%25\n"


def test_foreign_output_cannot_start_a_workflow_command():
    quoted = log.quote("::stop-commands::x\n::error::y")
    assert all(not line.startswith("::") for line in quoted.splitlines())


# ---------- subprocesses ----------

def test_git_error_names_the_subcommand_not_the_config_flags(tmp_path):
    with pytest.raises(SyncError, match="git log failed"):
        proc.git(tmp_path, "-c", "user.name=x", "log")


def test_missing_binary_and_timeouts_are_sync_errors(tmp_path):
    with pytest.raises(SyncError, match="cannot run"):
        proc.run(["no-such-binary-x"], tmp_path, 5)
    with pytest.raises(SyncError, match="timed out"):
        proc.run(["sleep", "5"], tmp_path, 0.2)


def test_fetch_refuses_an_option_as_ref(tmp_path):
    with pytest.raises(SyncError, match="not a valid"):
        fetch("https://git.x/o/r.git", "--upload-pack=touch x", tmp_path / "x")


# ---------- assemble: links and files that point out of the source ----------

def test_symlinked_layer_is_refused(tmp_path):
    outside = tmp_path / "outside"
    make(outside, {"token": "TOP"})
    src = source(tmp_path, "layers: [a]\n", {})
    (src / "template/layers").mkdir(parents=True, exist_ok=True)
    os.symlink(outside, src / "template/layers/a")
    with pytest.raises(SyncError, match="symlink"):
        assemble(src, "go", tmp_path / "out")
    assert not (tmp_path / "out/token").exists()


def test_symlinked_template_config_is_refused(tmp_path):
    src = tmp_path / "src"
    (src / "template/templates").mkdir(parents=True)
    make(src / "template/layers", {"a/f": "x"})
    (tmp_path / "evil.yml").write_text("layers: [a]\n")
    os.symlink(tmp_path / "evil.yml", src / "template/templates/go.yml")
    with pytest.raises(SyncError, match="symlink"):
        assemble(src, "go", tmp_path / "out")


@pytest.mark.parametrize("target", ["ABSOLUTE", "../../../outside", "../a/f", "../../x"])
def test_symlink_leaving_its_layer_is_refused(tmp_path, target):
    src = source(tmp_path, "layers: [a, b]\n", {"a/f": "x", "b/ok": "y"})
    os.symlink(str(tmp_path / "outside") if target == "ABSOLUTE" else target, src / "template/layers/b/link")
    with pytest.raises(SyncError, match="leaves the template"):
        assemble(src, "go", tmp_path / "out")


def test_relative_symlink_inside_the_layer_is_kept(tmp_path):
    src = source(tmp_path, "layers: [a]\n", {"a/d/real": "x"})
    os.symlink("d/real", src / "template/layers/a/alias")
    out = tmp_path / "out"
    assemble(src, "go", out)
    assert os.readlink(out / "alias") == "d/real"


def test_check_symlinks_catches_links_in_a_fetched_template(tmp_path):
    make(tmp_path / "t", {"a": "x"})
    os.symlink(tmp_path / "outside", tmp_path / "t/b")
    with pytest.raises(SyncError):
        check_symlinks(tmp_path / "t")


def test_yaml_errors_do_not_quote_the_file(tmp_path):
    path = tmp_path / "a.yml"
    path.write_text("TOPSECRET: [unclosed\n")
    with pytest.raises(SyncError) as error:
        load_yaml(path, "a.yml")
    assert "TOPSECRET" not in str(error.value)


def test_huge_yaml_is_refused(tmp_path):
    path = tmp_path / "a.yml"
    path.write_text("a: " + "x" * (2 << 20))
    with pytest.raises(SyncError, match="larger"):
        load_yaml(path, "a.yml")


# ---------- Gitea client ----------

@pytest.fixture
def raw_server():
    seen, behaviour = [], {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            behaviour["handle"](self)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen, behaviour
    httpd.shutdown()


def reply(handler, status, body=b"", headers=()):
    handler.send_response(status)
    for key, value in headers:
        handler.send_header(key, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def test_api_does_not_follow_redirects(raw_server):
    url, seen, behaviour = raw_server
    behaviour["handle"] = lambda h: reply(h, 302, headers=[("Location", f"{url}/elsewhere")])
    with pytest.raises(SyncError, match="302"):
        Gitea(url, "o/r", "tok").repo_info()
    assert seen == ["/api/v1/repos/o/r"]


def test_api_answer_that_is_not_json_is_a_clean_error(raw_server):
    url, _, behaviour = raw_server
    behaviour["handle"] = lambda h: reply(h, 200, b"<html>")
    with pytest.raises(SyncError, match="not JSON"):
        Gitea(url, "o/r", "tok").repo_info()


def test_api_response_size_is_capped(raw_server, monkeypatch):
    url, _, behaviour = raw_server
    monkeypatch.setattr("template_sync.gitea.MAX_RESPONSE_BYTES", 10)
    behaviour["handle"] = lambda h: reply(h, 200, b'{"a": "' + b"x" * 100 + b'"}')
    with pytest.raises(SyncError, match="too large"):
        Gitea(url, "o/r", "tok").repo_info()


def test_api_pagination_that_never_ends_is_cut_off(raw_server, monkeypatch):
    url, seen, behaviour = raw_server
    monkeypatch.setattr("template_sync.gitea.MAX_PAGES", 3)
    behaviour["handle"] = lambda h: reply(h, 200, b'[{"number": 1}]')
    with pytest.raises(SyncError, match="giving up"):
        Gitea(url, "o/r", "tok").open_pulls("main")
    assert len(seen) == 3


def test_api_client_does_not_expose_the_token_in_repr():
    assert "tok" not in repr(Gitea("https://git.x", "o/r", "tok"))


# ---------- publishing ----------

def test_pull_request_from_a_fork_with_the_same_branch_is_not_ours(world):  # noqa: F811
    world.publish({"a.txt": "2\n"})
    world.api.pulls[0]["head"]["repo"] = {"full_name": "evil/r"}
    world.api.pulls[0]["title"] = "theirs"
    result = world.publish({"a.txt": "2\n"})
    assert result.pr_number == 2
    assert world.api.pulls[0]["title"] == "theirs" and world.api.pulls[0]["state"] == "open"


@pytest.mark.parametrize("sha", ["", "main", "abc 1", "../x", "ABCDEF1", "a" * 70])
def test_sha_pasted_into_names_must_be_hex(world, sha):  # noqa: F811
    with pytest.raises(SyncError):
        world.publish({"a.txt": "2\n"}, sha=sha)


# ---------- end to end ----------

def test_importing_the_entrypoint_does_not_run_it():
    importlib.import_module("template_sync.__main__")


def test_update_merges_the_pinned_commit_of_the_template(server_world, tmp_path):
    service(server_world)
    done = server_world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    pinned = git(tmp_path / "srv/template/go.git", "rev-parse", "main")
    assert pinned[:7] in server_world.pulls[0]["title"]


@pytest.mark.parametrize("name", ["template-ref", "source-ref", "base-branch", "pr-branch"])
def test_option_like_inputs_stop_the_run_before_anything_is_cloned(server_world, tmp_path, name):
    service(server_world)
    marker = tmp_path / "pwned"
    done = server_world.run("apps/svc", mode="update", **{name: f"--upload-pack=touch {marker}"})
    assert done.returncode == 1 and "::error::" in done.stdout and not marker.exists()


def test_template_with_a_link_out_of_it_is_refused_before_merging(server_world, tmp_path):
    service(server_world)
    seed = tmp_path / "seed/template-go"
    os.symlink(tmp_path / "outside", seed / "leak")
    git(seed, "add", "leak")
    git(seed, "commit", "-q", "-m", "link")
    git(seed, "push", "-q", "origin", "main")
    done = server_world.run("apps/svc", mode="update")
    assert done.returncode == 1 and "leaves the template" in done.stdout and server_world.pulls == []


def test_token_never_reaches_the_job_log(server_world):
    service(server_world, edit={"ci.yml": CI.replace("line9: 9", "line9: mine")})
    done = server_world.run("apps/svc", mode="update", token="s3cr3t-token", on_conflict="fail")
    output = done.stdout + done.stderr
    assert done.returncode == 1
    assert "s3cr3t-token" not in output and base64.b64encode(b"oauth2:s3cr3t-token").decode() not in output


def test_a_marker_pointing_at_a_foreign_host_cannot_redirect_the_token(server_world):
    server_world.repo("apps/svc", {".template-sync.yml": "source: devops/template\nname: go\nsha: " + "a" * 40
                                   + "\ntemplate: https://evil.example/t/go\n"})
    done = server_world.run("apps/svc", mode="update")
    assert done.returncode == 1 and "owner/repository" in done.stdout


def test_assemble_source_check_ignores_case(server_world):
    server_world.repo("devops/template", DEVOPS)
    done = server_world.run("Devops/Template", mode="assemble", name="go")
    assert done.returncode == 1 and "source repository" in done.stdout


def test_check_refuses_a_layer_link_that_leaves_the_template(server_world, tmp_path):
    server_world.repo("devops/template", DEVOPS)
    seed = tmp_path / "seed/devops-template"
    os.symlink(tmp_path / "outside", seed / "template/layers/go/leak.yml")
    git(seed, "add", "-A", "-f")
    git(seed, "commit", "-q", "-m", "link")
    git(seed, "push", "-q", "origin", "main")
    done = server_world.run("devops/template", mode="check", name="go")
    assert done.returncode == 1 and "leaves the template" in done.stdout


def test_unwritable_outputs_file_fails_before_any_work(server_world, tmp_path):
    service(server_world)
    done = server_world.run("apps/svc", mode="update", extra_env={"GITHUB_OUTPUT": str(tmp_path / "no/such/dir/out")})
    assert done.returncode == 1 and "for the step outputs" in done.stdout and server_world.pulls == []
