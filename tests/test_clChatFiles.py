"""The project file list behind the chat's @file mentions (src/utils/clChatFiles.py)."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from utils import clChatFiles as cf

FILES = ["README.md", "boot.py", "src/clDaemon.py", "src/utils/clDaemonHelpers.py", "docs/context/daemon.md", "tests/test_clDaemon.py", "web/js/todo.js"]


class TestMatch:
    def test_a_name_starting_with_it_comes_before_a_name_containing_it_before_a_path(self):
        found = cf.match(FILES, "daemon")
        assert found[0] == "docs/context/daemon.md"                       # starts with it
        assert found.index("src/clDaemon.py") < found.index("src/utils/clDaemonHelpers.py")      # both contain it: the shorter first
        assert "boot.py" not in found

    def test_a_directory_part_matches_and_case_is_ignored(self):
        assert cf.match(FILES, "WEB/js") == ["web/js/todo.js"]
        assert cf.match(FILES, "src\\utils") == ["src/utils/clDaemonHelpers.py"]

    def test_an_empty_query_lists_the_first_files_and_the_limit_holds(self):
        assert cf.match(FILES, "", limit=2) == FILES[:2]
        assert len(cf.match(FILES, "s", limit=3)) == 3

    def test_nothing_matching_is_an_empty_list(self):
        assert cf.match(FILES, "zzz") == []


class TestListing:
    def test_git_ls_files_is_the_list(self, tmp_path):
        (tmp_path / "a.py").write_text("x"); (tmp_path / "sub").mkdir(); (tmp_path / "sub" / "b.py").write_text("x")
        ran = []

        def fake(cmd, **kw):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="sub/b.py\na.py\ngone.py\n", stderr="")
        assert cf.list_files(str(tmp_path), run=fake) == ["a.py", "sub/b.py"]            # sorted, and a deleted-but-tracked file is left out
        assert "--exclude-standard" in ran[0]

    def test_without_git_it_walks_and_skips_the_heavy_folders(self, tmp_path):
        for d in ("src", "models", ".venv", "node_modules", "data"):
            (tmp_path / d).mkdir(); (tmp_path / d / "f.txt").write_text("x")
        (tmp_path / "top.md").write_text("x")

        def broken(cmd, **kw):
            raise OSError("no git")
        assert cf.list_files(str(tmp_path), run=broken) == ["src/f.txt", "top.md"]


class TestIndex:
    def test_the_list_is_cached_for_a_minute(self):
        calls, now = [], [0.0]
        idx = cf.FileIndex("root", lister=lambda root: calls.append(root) or ["a.py"], clock=lambda: now[0])
        idx.find("a"); idx.find("a")
        assert len(calls) == 1
        now[0] = cf.CACHE_S + 1
        idx.find("a")
        assert len(calls) == 2

    def test_the_real_project_lists_this_file_and_not_the_models(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        found = cf.list_files(root)
        assert "src/clClaudeChat.py" in found and not any(p.startswith(("models/", ".venv/")) for p in found)
