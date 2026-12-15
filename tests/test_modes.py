import base64
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from helpers import commit, git, make_repo
from template_sync import marker
from template_sync.assemble import assemble
from template_sync.fsutil import iter_files
from template_sync.config import Config
from template_sync.errors import SyncError

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def world(tmp_path):
    pulls = []

    class Handler(BaseHTTPRequestHandler):
        def handle_any(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else {}
            path = self.path.split("?")[0]
            payload = {}
            if self.command == "GET" and path.endswith("/pulls"):
                first = "page=1" in self.path and "state=open" in self.path
                payload = [p for p in pulls if p["state"] == "open"] if first else []
            elif self.command == "POST" and path.endswith("/pulls"):
                pulls.append({**body, "number": len(pulls) + 1, "state": "open", "merged": False,
                              "base": {"ref": body["base"]}, "head": {"ref": body["head"]}})
                payload = {"number": len(pulls)}
            elif self.command == "PATCH":
                pulls[int(path.rsplit("/", 1)[1]) - 1].update(body)
            else:
                payload = {"default_branch": "main"}
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = handle_any

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}"

    class World:
        def repo(self, name, files):
            make_repo(tmp_path / "srv" / f"{name}.git", files, tmp_path / "seed" / name.replace("/", "-"))

        def show(self, name, spec):
            return git(tmp_path / "srv" / f"{name}.git", "show", spec)

        def run(self, repository, extra_env=None, **inputs):
            output = tmp_path / "output"
            output.write_text("")
            env = {**os.environ, "PYTHONPATH": str(ROOT), "GITHUB_SERVER_URL": url,
                   "GITHUB_REPOSITORY": repository, "GITHUB_REF": "refs/heads/main",
                   "GITHUB_OUTPUT": str(output), "INPUT_TOKEN": "tok",
                   "GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.file://{tmp_path}/srv/.insteadOf",
                   "GIT_CONFIG_VALUE_0": f"{url}/"}
            env.update(extra_env or {})
            env.update({f"INPUT_{k.upper().replace('_', '-')}": v for k, v in inputs.items()})
            done = subprocess.run([sys.executable, "-P", "-m", "template_sync"], env=env, cwd=tmp_path,
                                  capture_output=True, text=True)
            done.outputs = output.read_text()
            return done

    world = World()
    world.pulls, world.url, world.root = pulls, url, tmp_path
    yield world
    httpd.shutdown()


DEVOPS = {
    "template/templates/go.yml": "layers: [common, go]\n",
    "template/layers/common/.gitignore": ".idea/\n",
    "template/layers/go/.gitignore": "bin/\n",
    "template/layers/go/ci.yml": "a: 1\n",
}
CI = "".join(f"line{i}: {i}\n" for i in range(1, 11))


def test_assemble_mirrors_layers_into_the_template_repo(world):
    world.repo("devops/template", DEVOPS)
    world.repo("template/go", {"stale.txt": "x\n"})
    done = world.run("template/go", mode="assemble")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.show("template/go", "template-sync:.gitignore") == ".idea/\nbin/"
    with pytest.raises(subprocess.CalledProcessError):
        world.show("template/go", "template-sync:stale.txt")
    sha = git(world.root / "srv/devops/template.git", "rev-parse", "main")
    assert world.show("template/go", "template-sync:.template-sync.yml") == (
        "# Managed by template-sync, do not edit\nsource: devops/template\nname: go\n"
        f"sha: {sha}\ntemplate: template/go")
    assert done.outputs == "changed=true\npr-number=1\n"


def test_assemble_runs_from_the_source_with_a_target(world):
    world.repo("devops/template", DEVOPS)
    world.repo("template/go", {"stale.txt": "x\n"})
    done = world.run("devops/template", mode="assemble", target="template/go", name="go")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.show("template/go", "template-sync:.gitignore") == ".idea/\nbin/"
    assert "template: template/go" in world.show("template/go", "template-sync:.template-sync.yml")


def test_target_is_only_for_assemble(world):
    done = world.run("devops/template", mode="check", name="go", target="template/go")
    assert done.returncode == 1 and "target" in done.stdout


def test_assemble_refuses_to_run_inside_the_source(world):
    world.repo("devops/template", DEVOPS)
    done = world.run("devops/template", mode="assemble", name="go")
    assert done.returncode == 1 and "::error::" in done.stdout


def release(world, files, name="go"):
    """What assemble would do: a commit in devops/template, then the built files in template/<name>."""
    seed = world.root / "seed" / "devops-template"
    if seed.exists():
        commit(seed, files)
        git(seed, "push", "-q", "origin", "main")
    else:
        world.repo("devops/template", files)
    sha = git(seed, "rev-parse", "HEAD")
    out = world.root / f"built-{sha[:7]}"
    assemble(seed, name, out)
    marker.write(out, marker.Marker("devops/template", name, sha, f"template/{name}"))
    built = {path.relative_to(out).as_posix(): path.read_text() for path in iter_files(out)}
    target = world.root / "seed" / f"template-{name}"
    if target.exists():
        commit(target, built)
        git(target, "push", "-q", "origin", "main")
    else:
        world.repo(f"template/{name}", built)
    return built


def layers(ci):
    return {**DEVOPS, "template/layers/go/ci.yml": ci}


def service(world, edit=None, v2=CI.replace("line9: 9", "line9: nine")):
    """A repository made with the 'from template' button on v1, with local edits, after v2 was released."""
    built = release(world, layers(CI))
    world.repo("apps/svc", {**built, "main.go": "package main\n", **(edit or {})})
    release(world, layers(v2))


def test_update_merges_the_new_template_and_keeps_local_work(world):
    service(world, edit={"ci.yml": CI.replace("line1: 1", "line1: mine")})
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    merged = world.show("apps/svc", "template-sync:ci.yml")
    assert "line1: mine" in merged and "line9: nine" in merged and "<<<<" not in merged
    assert world.show("apps/svc", "template-sync:main.go") == "package main"
    new_sha = git(world.root / "srv/devops/template.git", "rev-parse", "main")
    assert f"sha: {new_sha}" in world.show("apps/svc", "template-sync:.template-sync.yml")
    assert world.pulls[0]["base"]["ref"] == "main"


def test_update_when_the_template_did_not_move_makes_no_pull_request(world):
    built = release(world, layers(CI))
    world.repo("apps/svc", {**built, "main.go": "x\n"})
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0 and world.pulls == [] and "changed=false" in done.outputs


def test_update_conflict_is_listed_and_not_automerged(world):
    service(world, edit={"ci.yml": CI.replace("line9: 9", "line9: mine")})
    done = world.run("apps/svc", mode="update", automerge="true")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ci.yml" in world.pulls[0]["body"] and "automerge" in done.stdout
    assert "<<<<<<<" in world.show("apps/svc", "template-sync:ci.yml")


def test_update_conflict_marks_the_pull_request_as_work_in_progress(world):
    service(world, edit={"ci.yml": CI.replace("line9: 9", "line9: mine")})
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.pulls[0]["title"].startswith("WIP: chore(template): update from template")


def test_update_without_conflicts_is_not_work_in_progress(world):
    service(world)
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not world.pulls[0]["title"].startswith("WIP")


def test_update_replaces_template_variables_like_gitea_did(world):
    """The service holds 'apps/svc' where the template says ${REPO_OWNER_LOWER}/${REPO_NAME_LOWER}."""
    v1 = {**layers(CI), "template/layers/go/.gitea/template": "ci.yml\n",
          "template/layers/go/ci.yml": CI + "image: ${REPO_OWNER_LOWER}/${REPO_NAME_LOWER}\n"}
    v2 = {**v1, "template/layers/go/ci.yml": CI + "image: ${REPO_OWNER_LOWER}/${REPO_NAME_LOWER}:v2\n"}
    built = release(world, v1)
    world.repo("apps/svc", {**built, "ci.yml": CI + "image: apps/svc\n", "main.go": "x\n"})
    release(world, v2)
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    merged = world.show("apps/svc", "template-sync:ci.yml")
    assert merged == (CI + "image: apps/svc:v2\n").strip() and "<<<<" not in merged
    assert not world.pulls[0]["title"].startswith("WIP")


def human_commit(world, repo, branch, files):
    """Somebody pushes to the branch of the pull request."""
    clone = world.root / "human" / repo.replace("/", "-")
    git(world.root, "clone", "-q", "-b", branch, str(world.root / "srv" / f"{repo}.git"), str(clone))
    commit(clone, files, "by a person")
    git(clone, "push", "-q", "origin", branch)
    return git(clone, "rev-parse", "HEAD")


def test_update_adds_the_new_template_on_top_of_work_in_the_pull_request(world):
    service(world, edit={"ci.yml": CI.replace("line1: 1", "line1: mine")})
    assert world.run("apps/svc", mode="update").returncode == 0
    human = human_commit(world, "apps/svc", "template-sync", {"main.go": "package main // edited by a person\n"})
    release(world, layers(CI.replace("line9: 9", "line9: nine").replace("line5: 5", "line5: five")))

    done = world.run("apps/svc", mode="update")

    assert done.returncode == 0, done.stdout + done.stderr
    assert len(world.pulls) == 1 and done.outputs == "changed=true\npr-number=1\n"
    assert world.show("apps/svc", "template-sync:main.go") == "package main // edited by a person"
    merged = world.show("apps/svc", "template-sync:ci.yml")
    assert "line1: mine" in merged and "line9: nine" in merged and "line5: five" in merged
    srv = world.root / "srv/apps/svc.git"
    git(srv, "merge-base", "--is-ancestor", human, "template-sync")  # nothing was rewritten
    new_sha = git(world.root / "srv/devops/template.git", "rev-parse", "main")
    assert f"sha: {new_sha}" in world.show("apps/svc", "template-sync:.template-sync.yml")
    assert not world.pulls[0]["title"].startswith("WIP")


def test_update_with_work_in_the_pull_request_and_nothing_new_changes_nothing(world):
    service(world)
    assert world.run("apps/svc", mode="update").returncode == 0
    human_commit(world, "apps/svc", "template-sync", {"main.go": "edited\n"})
    tip = git(world.root / "srv/apps/svc.git", "rev-parse", "template-sync")
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    assert git(world.root / "srv/apps/svc.git", "rev-parse", "template-sync") == tip
    assert "changed=false" in done.outputs


def test_update_conflict_on_top_of_work_in_the_pull_request_is_work_in_progress(world):
    service(world)
    assert world.run("apps/svc", mode="update").returncode == 0
    human_commit(world, "apps/svc", "template-sync", {"ci.yml": CI.replace("line5: 5", "line5: person").replace("line9: 9", "line9: nine")})
    release(world, layers(CI.replace("line9: 9", "line9: nine").replace("line5: 5", "line5: five")))
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "<<<<<<<" in world.show("apps/svc", "template-sync:ci.yml")
    assert world.pulls[0]["title"].startswith("WIP: ") and "ci.yml" in world.pulls[0]["body"]


def test_update_conflict_fail_pushes_nothing(world):
    service(world, edit={"ci.yml": CI.replace("line9: 9", "line9: mine")})
    done = world.run("apps/svc", mode="update", on_conflict="fail")
    assert done.returncode == 1 and world.pulls == [] and "ci.yml" in done.stdout


def test_update_removes_files_the_template_dropped(world):
    built = release(world, {**layers(CI), "template/layers/go/old.txt": "x\n"})
    world.repo("apps/svc", {**built, "main.go": "x\n"})
    release(world, {**layers(CI.replace("line9: 9", "line9: nine"))})
    # old.txt is still in template/go (release only adds); the template repo drops it like assemble does
    seed = world.root / "seed/template-go"
    git(seed, "rm", "-q", "old.txt")
    git(seed, "commit", "-q", "-m", "drop")
    git(seed, "push", "-q", "origin", "main")
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 0, done.stdout + done.stderr
    with pytest.raises(subprocess.CalledProcessError):
        world.show("apps/svc", "template-sync:old.txt")


def test_assemble_keeps_the_marker_while_the_files_stay_the_same(world):
    release(world, DEVOPS)
    seed = world.root / "seed/devops-template"
    commit(seed, {"README.md": "docs only\n"})
    git(seed, "push", "-q", "origin", "main")
    done = world.run("template/go", mode="assemble")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.pulls == [] and "changed=false" in done.outputs


@pytest.mark.parametrize("marker_text, message", [
    (None, ".template-sync.yml"),
    ("source: devops/template\nname: go\nsha: abc\ntemplate: template/go\n", "sha"),
    ("source: devops/template\nname: go\nsha: " + "a" * 40 + "\ntemplate: ../x\n", "template"),
    ("source: devops/template\nname: go\nsha: " + "a" * 40 + "\n", "exactly"),
])
def test_update_rejects_bad_markers(world, marker_text, message):
    files = {"main.go": "x\n"} | ({".template-sync.yml": marker_text} if marker_text else {})
    world.repo("apps/svc", files)
    done = world.run("apps/svc", mode="update")
    assert done.returncode == 1 and message in done.stdout


def test_check_passes_and_catches_duplicate_yaml_key(world):
    world.repo("devops/template", DEVOPS)
    done = world.run("devops/template", mode="check", name="go")
    assert done.returncode == 0, done.stdout + done.stderr
    broken = {**DEVOPS, "template/layers/common/ci.yml": "a: 0\n"}
    world.repo("devops/broken", broken)
    done = world.run("devops/broken", mode="check", name="go", source="devops/broken")
    assert done.returncode == 1 and "ci.yml" in done.stdout


def env(**extra):
    return {"INPUT_MODE": "update", "INPUT_TOKEN": "t", "GITHUB_SERVER_URL": "https://git.x",
            "GITHUB_REPOSITORY": "o/r", **extra}


def test_token_is_scoped_to_the_server_and_appended_to_git_config():
    result = Config.from_env(env(GIT_CONFIG_COUNT="1")).git_env({"GIT_CONFIG_COUNT": "1"})
    assert result["GIT_CONFIG_COUNT"] == "4"
    assert result["GIT_CONFIG_KEY_1"] == "http.https://git.x/.extraheader"
    assert base64.b64decode(result["GIT_CONFIG_VALUE_1"].split()[-1]) == b"oauth2:t"


@pytest.mark.parametrize("extra", [{"INPUT_MODE": "x"}, {"INPUT_TOKEN": ""}, {"INPUT_ON-CONFLICT": "x"},
                                   {"INPUT_DRY-RUN": "yes"}, {"INPUT_MODE": "check"}])
def test_bad_inputs(extra):
    with pytest.raises(SyncError):
        Config.from_env(env(**extra))


def test_action_yml_declares_every_input():
    import yaml
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    read = set(re.findall(r'get\("([a-z_-]+)"', (ROOT / "template_sync/config.py").read_text()))
    assert read == set(action["inputs"]) and action["runs"]["using"] == "docker" and action["runs"]["image"].startswith("docker://")


@pytest.mark.parametrize("key", ["INPUT_COMMITTER_NAME", "INPUT_COMMITTER-NAME"])
def test_input_names_work_with_underscore_and_hyphen_forms(key):
    config = Config.from_env({"INPUT_MODE": "update", "INPUT_TOKEN": "t", key: "repo_bot",
                              "GITHUB_SERVER_URL": "https://git.example.com", "GITHUB_REPOSITORY": "a/b"})
    assert config.bot_name == "repo_bot"


def test_version_is_semver():
    from template_sync import __version__
    assert re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", __version__)


@pytest.mark.parametrize("value, expected", [("0", 0), ("2.5", 2.5), ("-1", 0), ("900", 60)])
def test_exit_delay_is_clamped(monkeypatch, value, expected):
    from template_sync import __main__ as entry
    slept = []
    monkeypatch.setattr(entry.time, "sleep", slept.append)
    entry._linger({"EXIT_DELAY": value})
    assert slept == [expected]


def test_exit_delay_ignores_garbage(monkeypatch):
    from template_sync import __main__ as entry
    slept = []
    monkeypatch.setattr(entry.time, "sleep", slept.append)
    entry._linger({"EXIT_DELAY": "soon"})
    assert slept == []
