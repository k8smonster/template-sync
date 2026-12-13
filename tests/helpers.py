import subprocess
from pathlib import Path

BOT = "template-sync@noreply.test"


def git(cwd, *args):
    env_args = ["-c", "user.name=t", "-c", "user.email=human@test", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *env_args, *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def make_repo(bare: Path, files: dict, work: Path):
    """Create a bare repository on branch main holding files."""
    bare.parent.mkdir(parents=True, exist_ok=True)
    git(bare.parent, "init", "-q", "--bare", "-b", "main", str(bare))
    git(bare.parent, "clone", "-q", str(bare), str(work))
    git(work, "checkout", "-q", "-B", "main")
    commit(work, files)
    git(work, "push", "-q", "origin", "main")


def commit(work, files, message="c"):
    for path, content in files.items():
        p = work / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    git(work, "add", "-A", "-f")
    git(work, "commit", "-q", "-m", message)


class FakeApi:
    def __init__(self):
        self.pulls, self.calls = [], []

    def repo_info(self):
        return {"default_merge_style": "squash", "default_branch": "main", "full_name": "o/r"}

    def open_pulls(self, base):
        return [p for p in self.pulls if p["state"] == "open" and p["base"]["ref"] == base]

    def closed_pulls(self, base):
        return [p for p in self.pulls if p["state"] == "closed" and p["base"]["ref"] == base]

    def create_pull(self, base, head, title, body, labels, reviewers):
        number = len(self.pulls) + 1
        self.pulls.append({"number": number, "state": "open", "title": title, "body": body, "merged": False,
                           "base": {"ref": base}, "head": {"ref": head, "sha": "", "repo": {"full_name": "o/r"}}})
        self.calls.append(("create", head, labels, reviewers))
        return number

    def update_pull(self, number, **fields):
        self.pulls[number - 1].update(fields)
        self.calls.append(("update", number, fields))

    def label_ids(self, names):
        return list(range(1, len(names) + 1))

    def set_labels(self, number, ids):
        self.calls.append(("labels", number, ids))

    def request_reviewers(self, number, names):
        self.calls.append(("reviewers", number, names))

    def automerge(self, number, style):
        self.calls.append(("automerge", number, style))
