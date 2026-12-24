import subprocess

import pytest

from tools.build_landlab import checkout


def git(directory, *args):
    return subprocess.check_output(
        ["git", "-C", str(directory), *args], text=True, stderr=subprocess.PIPE,
    ).strip()


@pytest.fixture
def upstream(tmp_path):
    source = tmp_path / "upstream"
    source.mkdir()
    git(source, "init")
    (source / "source.txt").write_text("original\n", encoding="utf-8")
    git(source, "add", "source.txt")
    git(
        source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-m", "Create test fixture",
    )
    revision = git(source, "rev-parse", "HEAD")
    git(source, "tag", "test-release")
    return source, revision


@pytest.mark.parametrize("tag", [None, "test-release"])
def test_source_checkout_pins_revision_and_rejects_tracked_edits(tmp_path, upstream, tag):
    source, revision = upstream
    root = tmp_path / "cache"
    local = checkout(root, "fixture", str(source), tag, revision)
    assert git(local, "rev-parse", "HEAD") == revision
    assert (local / "source.txt").read_text(encoding="utf-8") == "original\n"
    assert checkout(root, "fixture", str(source), tag, revision) == local
    (local / "source.txt").write_text("local modification\n", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        checkout(root, "fixture", str(source), tag, revision)
    assert (local / "source.txt").read_text(encoding="utf-8") == "local modification\n"


def test_existing_checkout_rejects_wrong_revision_without_resetting(tmp_path, upstream):
    source, revision = upstream
    root = tmp_path / "cache"
    local = checkout(root, "fixture", str(source), None, revision)
    with pytest.raises(RuntimeError, match="expected revision"):
        checkout(root, "fixture", str(source), None, "0" * 40)
    assert git(local, "rev-parse", "HEAD") == revision
