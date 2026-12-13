import pytest
from helpers import BOT, FakeApi, commit, git, make_repo
from template_sync.errors import SyncError
from template_sync.gitops import PublishOptions, publish


@pytest.fixture
def world(tmp_path):
    bare = tmp_path / "remote.git"
    make_repo(bare, {"a.txt": "1\n"}, tmp_path / "seed")

    class World:
        api = FakeApi()
        count = 0

        def work(self, files):
            self.count += 1
            path = tmp_path / f"w{self.count}"
            git(tmp_path, "clone", "-q", str(bare), str(path))
            for name, content in files.items():
                (path / name).write_text(content)
            return path

        def publish(self, files, sha="abc1234", **options):
            opts = PublishOptions(bot_email=BOT, **{"title": "t {sha}", "body": "b", **options})
            return publish(self.work(files), self.api, opts, sha)

        def remote(self, ref="template-sync"):
            return git(bare, "rev-parse", ref)

    world = World()
    world.bare, world.tmp = bare, tmp_path
    return world


def test_new_pull_request(world):
    result = world.publish({"a.txt": "2\n"}, labels=["x"], reviewers=["bob"], assignees=["al"])
    assert (result.changed, result.pr_number) == (True, 1)
    assert git(world.bare, "show", "template-sync:a.txt") == "2"
    assert git(world.bare, "show", "main:a.txt") == "1"
    assert world.api.pulls[0]["title"] == "t abc1234"
    assert ("reviewers", 1, ["bob"]) in world.api.calls
    assert ("update", 1, {"assignees": ["al"]}) in world.api.calls


def test_second_run_updates_without_push(world):
    world.publish({"a.txt": "2\n"})
    before = world.remote()
    result = world.publish({"a.txt": "2\n"})
    assert result.pr_number == 1 and world.remote() == before and len(world.api.pulls) == 1


def test_no_difference_closes_stale_pull_request(world):
    world.publish({"a.txt": "2\n"})
    result = world.publish({})
    assert not result.changed and world.api.pulls[0]["state"] == "closed"


def test_pr_branch_equal_to_base_is_refused(world):
    before = world.remote("main")
    with pytest.raises(SyncError):
        world.publish({"a.txt": "2\n"}, pr_branch="main")
    assert world.remote("main") == before


def test_ignored_files_are_committed(world):
    world.publish({".gitignore": "*.env\n", "example.env": "A=\n"})
    assert git(world.bare, "show", "template-sync:example.env") == "A="


def human_commit(world):
    path = world.tmp / "human"
    git(world.tmp, "clone", "-q", "-b", "template-sync", str(world.bare), str(path))
    commit(path, {"fix.txt": "resolved\n"})
    git(path, "push", "-q", "origin", "template-sync")
    return world.remote()


def test_human_commits_are_left_alone_until_merged(world, capsys):
    world.publish({"a.txt": "2\n"})
    theirs = human_commit(world)
    result = world.publish({"a.txt": "3\n"})
    assert not result.changed and world.remote() == theirs
    assert "::warning::" in capsys.readouterr().out
    world.api.pulls[0].update(state="closed", merged=True, head={"ref": "template-sync", "sha": theirs, "repo": {"full_name": "o/r"}})
    assert world.publish({"a.txt": "3\n"}).changed
    assert world.remote() != theirs


def test_sha_in_branch_name_closes_older_pull_request(world):
    world.publish({"a.txt": "2\n"}, sha="aaa", pr_branch="sync/{sha}")
    world.publish({"a.txt": "3\n"}, sha="bbb", pr_branch="sync/{sha}")
    assert [p["state"] for p in world.api.pulls] == ["closed", "open"]


def test_automerge_uses_repo_merge_style(world):
    world.publish({"a.txt": "2\n"}, automerge=True)
    assert ("automerge", 1, "squash") in world.api.calls


def test_dry_run_writes_nothing(world):
    result = world.publish({"a.txt": "2\n"}, dry_run=True)
    assert result.changed and result.pr_number is None and world.api.calls == []
    assert git(world.bare, "branch", "--list", "template-sync") == ""
