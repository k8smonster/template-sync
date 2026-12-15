import pytest
from template_sync import expand
from template_sync.errors import SyncError

VALUES = expand.variables(
    expand.RepoFacts.build("Apps/My-Svc", "https://git.example.com", {"description": "the service"}),
    expand.RepoFacts.build("template/go", "https://git.example.com"))


@pytest.mark.parametrize("text, expected", [
    ("${REPO_NAME}", "My-Svc"),
    ("$REPO_OWNER_LOWER/$REPO_NAME_LOWER", "apps/my-svc"),
    ("${REPO_OWNER_UPPER}", "APPS"),
    ("${REPO_NAME_TITLE} ${TEMPLATE_NAME}", "My-Svc go"),
    ("${REPO_DESCRIPTION}", "the service"),
    ("${REPO_HTTPS_URL}", "https://git.example.com/Apps/My-Svc.git"),
    ("${REPO_LINK}", "/Apps/My-Svc"),
    # what Gitea really does: an unknown name stands for itself, so this expression is broken by it
    ("registry: ${{ env.REGISTRY }}", "registry: { env.REGISTRY }"),
    # and these are the ways to keep an expression
    ("$${{ env.REGISTRY }}", "${{ env.REGISTRY }}"),
    ("$${{{ env.REGISTRY }}}", "${{{ env.REGISTRY }}}"),
    ("$UNKNOWN and ${UNKNOWN}", "UNKNOWN and UNKNOWN"),
    ("price: 5$", "price: 5$"),
    ("a $ b", "a $ b"),
    ("${}", ""),
    ("${unclosed", "unclosed"),
    ("no variables", "no variables"),
])
def test_expand_follows_gitea(text, expected):
    assert expand.expand(text, VALUES) == expected


@pytest.mark.parametrize("pattern, path, matches", [
    ("**", "a/b/c.txt", True),
    ("*.yml", "ci.yml", True),
    ("*.yml", "dir/ci.yml", False),
    ("**/*.yml", "a/b/ci.yml", True),
    (".gitea/workflows/*.yml", ".gitea/workflows/build.yml", True),
    ("README.{md,txt}", "README.txt", True),
    ("README.{md,txt}", "README.rst", False),
    ("file?.go", "file1.go", True),
    ("file?.go", "file/.go", False),
    ("[!a]x", "bx", True),
    ("[!a]x", "ax", False),
    ("a.b", "aXb", False),
])
def test_glob(pattern, path, matches):
    assert bool(expand._glob(pattern).fullmatch(path)) is matches


def test_expand_tree_touches_only_listed_text_files(tmp_path):
    (tmp_path / ".gitea").mkdir()
    (tmp_path / ".gitea/template").write_text("\n  *.yml  \n\n")
    (tmp_path / "ci.yml").write_text("image: ${REPO_NAME_LOWER}\n")
    (tmp_path / "other.txt").write_text("image: ${REPO_NAME_LOWER}\n")
    (tmp_path / "bin.yml").write_bytes(b"\xff\x00${REPO_NAME}")
    assert expand.expand_tree(tmp_path, VALUES) == ["ci.yml"]
    assert (tmp_path / "ci.yml").read_text() == "image: my-svc\n"
    assert (tmp_path / "other.txt").read_text() == "image: ${REPO_NAME_LOWER}\n"
    assert (tmp_path / "bin.yml").read_bytes() == b"\xff\x00${REPO_NAME}"


def test_expand_tree_without_a_config_does_nothing(tmp_path):
    (tmp_path / "ci.yml").write_text("${REPO_NAME}\n")
    assert expand.expand_tree(tmp_path, VALUES) == []
    assert (tmp_path / "ci.yml").read_text() == "${REPO_NAME}\n"


@pytest.mark.parametrize("config", ["[abc\n", "{a,b\n", "x" * 300 + "\n", "a\n" * 300])
def test_bad_config_is_an_error(tmp_path, config):
    (tmp_path / ".gitea").mkdir()
    (tmp_path / ".gitea/template").write_text(config)
    with pytest.raises(SyncError):
        expand.expand_tree(tmp_path, VALUES)


def test_config_that_is_a_symlink_is_refused(tmp_path):
    (tmp_path / ".gitea").mkdir()
    (tmp_path / "outside").write_text("**\n")
    (tmp_path / ".gitea/template").symlink_to("../outside")
    with pytest.raises(SyncError):
        expand.expand_tree(tmp_path, VALUES)
