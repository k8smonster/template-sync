import os
import pytest
from template_sync.assemble import assemble
from template_sync.errors import SyncError


def make(root, files):
    for path, content in files.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if isinstance(content, bytes) else content.encode())


def source(tmp_path, cfg, files):
    src = tmp_path / "src"
    make(src, {"template/templates/go.yml": cfg})
    make(src / "template/layers", files)
    return src


def run(tmp_path, cfg, files):
    out = tmp_path / "out"
    assemble(source(tmp_path, cfg, files), "go", out)
    return out


AB = "layers: [a, b]\n"


def test_appends_in_layer_order_and_adds_newline(tmp_path):
    out = run(tmp_path, AB, {"a/project/.gitignore": ".idea/", "b/project/.gitignore": "bin/\n"})
    assert (out / "project/.gitignore").read_text() == ".idea/\nbin/\n"


def test_overwrite_glob_lets_later_layer_replace(tmp_path):
    cfg = AB + 'overwrite: ["project/Dockerfile", "project/**/*.json"]\n'
    out = run(tmp_path, cfg, {
        "a/project/Dockerfile": "A\n", "b/project/Dockerfile": "B\n",
        "a/project/x/y/c.json": "1", "b/project/x/y/c.json": "2",
        "a/project/c.json": "1", "b/project/c.json": "2",
    })
    assert (out / "project/Dockerfile").read_text() == "B\n"
    assert (out / "project/x/y/c.json").read_text() == "2"
    assert (out / "project/c.json").read_text() == "2"


@pytest.mark.parametrize("cfg", ["layers: []\n", "layers: [nope]\n", "{}\n", "layers: a\n",
                                 "layers: [../a]\n", "layers: [a]\noverride: {}\n"])
def test_bad_config_fails(tmp_path, cfg):
    with pytest.raises(SyncError):
        run(tmp_path, cfg, {"a/f": "x"})


def test_only_empty_layers_fail(tmp_path):
    src = source(tmp_path, "layers: [a]\n", {})
    (src / "template/layers/a").mkdir(parents=True)
    with pytest.raises(SyncError):
        assemble(src, "go", tmp_path / "out")


def test_bad_name_fails(tmp_path):
    with pytest.raises(SyncError):
        assemble(source(tmp_path, AB, {}), "../go", tmp_path / "out")


def test_binary_twice_needs_overwrite(tmp_path):
    files = {"a/logo": b"\0a", "b/logo": b"\0b"}
    with pytest.raises(SyncError, match="logo"):
        run(tmp_path, AB, files)
    out = tmp_path / "out2"
    assemble(source(tmp_path, AB + "overwrite: [logo]\n", files), "go", out)
    assert (out / "logo").read_bytes() == b"\0b"


def test_symlink_clash_fails(tmp_path):
    src = source(tmp_path, AB, {"a/f": "x"})
    (src / "template/layers/b").mkdir(parents=True)
    os.symlink("/etc/hostname", src / "template/layers/b/f")
    with pytest.raises(SyncError):
        assemble(src, "go", tmp_path / "out")


def test_layer_cannot_bring_its_own_marker(tmp_path):
    with pytest.raises(SyncError, match="template-sync.yml"):
        run(tmp_path, AB, {"a/.template-sync.yml": "x"})


def test_exec_bit_kept(tmp_path):
    src = source(tmp_path, "layers: [a]\n", {"a/run.sh": "#!/bin/sh\n"})
    (src / "template/layers/a/run.sh").chmod(0o755)
    assemble(src, "go", tmp_path / "out")
    assert os.access(tmp_path / "out/run.sh", os.X_OK)
