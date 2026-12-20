"""training/tools/swap_models.py: back up, replace, wait for a busy file, and never leave a half swap."""
import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "training", "tools"))
import swap_models

FILES = {"new/a.gguf": "a.gguf", "new/b.gguf": "b.gguf"}


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "new").mkdir()
    for n in ("a", "b"):
        (tmp_path / "models" / f"{n}.gguf").write_bytes(f"old {n}".encode())
        (tmp_path / "new" / f"{n}.gguf").write_bytes(f"new {n}".encode())
    return tmp_path


def read(p):
    return open(p, "rb").read().decode()


def test_the_files_are_replaced_and_the_old_ones_kept(tree):
    logs = []
    assert swap_models.swap(str(tree), FILES, "test", wait_s=1, log=logs.append) is True
    assert read(tree / "models" / "a.gguf") == "new a" and read(tree / "models" / "b.gguf") == "new b"
    assert read(tree / "models" / "backup_before_test" / "a.gguf") == "old a"
    assert not [f for f in os.listdir(tree / "models") if f.endswith(".new")]


def test_a_second_run_does_not_overwrite_the_first_backup(tree):
    swap_models.swap(str(tree), FILES, "test", wait_s=1, log=lambda m: None)
    (tree / "new" / "a.gguf").write_bytes(b"newer a")
    swap_models.swap(str(tree), FILES, "test", wait_s=1, log=lambda m: None)
    assert read(tree / "models" / "backup_before_test" / "a.gguf") == "old a"          # the original, not the first swap's result
    assert read(tree / "models" / "a.gguf") == "newer a"


def test_a_missing_new_file_changes_nothing(tree):
    os.remove(tree / "new" / "b.gguf")
    assert swap_models.swap(str(tree), FILES, "test", wait_s=1, log=lambda m: None) is False
    assert read(tree / "models" / "a.gguf") == "old a" and not (tree / "models" / "backup_before_test").exists()


def test_a_busy_file_is_waited_for_then_replaced(tree, monkeypatch):
    real, calls = os.replace, {"n": 0}

    def busy_twice(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("in use")
        return real(src, dst)
    monkeypatch.setattr(swap_models.os, "replace", busy_twice)
    logs = []
    assert swap_models.swap(str(tree), FILES, "test", wait_s=10, log=logs.append, poll_s=0.01) is True
    assert any("waiting for the daemon" in m for m in logs) and read(tree / "models" / "a.gguf") == "new a"


def test_a_file_that_never_frees_up_gives_up_and_says_so(tree, monkeypatch):
    def always_busy(src, dst):
        raise PermissionError("in use")
    monkeypatch.setattr(swap_models.os, "replace", always_busy)
    logs = []
    assert swap_models.swap(str(tree), FILES, "test", wait_s=0.05, log=logs.append, poll_s=0.01) is False
    assert read(tree / "models" / "a.gguf") == "old a" and any("still in use" in m for m in logs)
    assert not [f for f in os.listdir(tree / "models") if f.endswith(".new")]
