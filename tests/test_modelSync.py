"""Keeping the downloaded SLMs in step with the published ones (src/nlp/clModelSync.py) and uploading a retrain (training/tools/publish_models.py)."""
import hashlib
import json
import os
import sys
import urllib.error
from email.message import Message
from unittest.mock import MagicMock

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'src'))
sys.path.insert(0, os.path.join(ROOT, 'training', 'tools'))
from nlp import clModelSync as sync
from nlp.clSLM import ensure_gguf_exists
import publish_models


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def headers(**kv):
    m = Message()
    for k, v in kv.items():
        m[k.replace("_", "-")] = v
    return m


@pytest.fixture
def model(tmp_path):
    path = tmp_path / "m.gguf"
    path.write_bytes(b"old model")
    return str(path)


def fake_download(content):
    def download(url, dest):
        with open(dest, "wb") as f:
            f.write(content)
    return download


class TestFingerprint:
    def _opener(self, mocker, error=None, response=None):
        opener = MagicMock()
        if error:
            opener.open.side_effect = error
        else:
            opener.open.return_value = response
        mocker.patch("nlp.clModelSync.urllib.request.build_opener", return_value=opener)

    def test_a_hugging_face_redirect_carries_the_sha256(self, mocker):
        self._opener(mocker, error=urllib.error.HTTPError("u", 302, "Found", headers(X_Linked_ETag='"abc123"', ETag='"zzz"'), None))
        assert sync.remote_fingerprint("https://huggingface.co/x") == "abc123"

    def test_another_server_falls_back_to_its_etag(self, mocker):
        self._opener(mocker, response=MagicMock(headers=headers(ETag='W/"v7"')))
        assert sync.remote_fingerprint("https://example.com/m.gguf") == "etag:v7"

    def test_a_missing_file_or_no_network_is_no_answer(self, mocker):
        self._opener(mocker, error=urllib.error.HTTPError("u", 404, "No", headers(), None))
        assert sync.remote_fingerprint("u") is None
        self._opener(mocker, error=OSError("offline"))
        assert sync.remote_fingerprint("u") is None


class TestStageUpdate:
    def test_offline_changes_nothing(self, model, mocker):
        mocker.patch.object(sync, "remote_fingerprint", return_value=None)
        assert sync.stage_update(model, "u") == "offline"

    def test_the_published_file_is_current(self, model, mocker):
        mocker.patch.object(sync, "remote_fingerprint", return_value=sha(b"old model"))
        assert sync.stage_update(model, "u") == "current"
        assert sync.read_record(model)["remote"] == sha(b"old model")           # adopted: from now on it follows the published file

    def test_a_file_that_was_never_synced_and_differs_is_kept(self, model, mocker):
        """A model trained here, or copied by hand: the old published one must not overwrite it."""
        mocker.patch.object(sync, "remote_fingerprint", return_value=sha(b"published"))
        download = MagicMock()
        assert sync.stage_update(model, "u", download=download, log=lambda *_: None) == "local-differs"
        download.assert_not_called()

    def test_a_newer_published_file_is_staged_for_the_next_start(self, model, mocker):
        sync.mark_synced(model, sha(b"old model"))
        mocker.patch.object(sync, "remote_fingerprint", return_value=sha(b"NEW model"))
        assert sync.stage_update(model, "u", download=fake_download(b"NEW model"), log=lambda *_: None) == "staged"
        assert open(model, "rb").read() == b"old model"                         # the model in use is untouched
        assert open(model + ".new", "rb").read() == b"NEW model"

    def test_a_download_that_does_not_match_the_hash_is_thrown_away(self, model, mocker):
        sync.mark_synced(model, sha(b"old model"))
        mocker.patch.object(sync, "remote_fingerprint", return_value=sha(b"NEW model"))
        assert sync.stage_update(model, "u", download=fake_download(b"corrupt"), log=lambda *_: None) == "failed"
        assert not os.path.exists(model + ".new") and not os.path.exists(model + ".new.part")

    def test_a_model_changed_here_since_the_sync_is_never_replaced(self, model, mocker):
        sync.mark_synced(model, sha(b"old model"))
        with open(model, "wb") as f:
            f.write(b"my own retrain, longer")
        mocker.patch.object(sync, "remote_fingerprint", return_value=sha(b"NEW model"))
        download = MagicMock()
        assert sync.stage_update(model, "u", download=download, log=lambda *_: None) == "local-changed"
        download.assert_not_called()

    def test_a_failed_download_leaves_the_model_alone(self, model, mocker):
        sync.mark_synced(model, sha(b"old model"))
        mocker.patch.object(sync, "remote_fingerprint", return_value=sha(b"NEW model"))
        boom = MagicMock(side_effect=OSError("network dropped"))
        assert sync.stage_update(model, "u", download=boom, log=lambda *_: None) == "failed"
        assert open(model, "rb").read() == b"old model"


class TestApplyStaged:
    def _stage(self, model, content=b"NEW model"):
        with open(model + ".new", "wb") as f:
            f.write(content)
        with open(model + ".new.json", "w") as f:
            json.dump({"remote": sha(content)}, f)

    def test_the_staged_file_replaces_the_model_and_is_recorded(self, model):
        sync.mark_synced(model, sha(b"old model"))
        self._stage(model)
        assert sync.apply_staged(model, log=lambda *_: None) is True
        assert open(model, "rb").read() == b"NEW model" and not os.path.exists(model + ".new")
        assert sync.read_record(model)["remote"] == sha(b"NEW model")

    def test_it_is_dropped_if_the_model_changed_meanwhile(self, model):
        sync.mark_synced(model, sha(b"old model"))
        self._stage(model)
        with open(model, "wb") as f:
            f.write(b"swapped in by hand, a different size")
        assert sync.apply_staged(model, log=lambda *_: None) is False
        assert open(model, "rb").read() == b"swapped in by hand, a different size" and not os.path.exists(model + ".new")

    def test_nothing_staged_is_nothing_to_do(self, model):
        assert sync.apply_staged(model) is False


class TestWhereItIsCalled:
    def test_an_existing_model_is_refreshed_when_the_setting_is_on(self, model, mocker):
        apply, refresh = mocker.patch.object(sync, "apply_staged"), mocker.patch.object(sync, "refresh_in_background")
        assert ensure_gguf_exists(model, "https://x/m.gguf", "T", auto_update=True) is True
        apply.assert_called_once_with(model)
        refresh.assert_called_once_with(model, "https://x/m.gguf")

    def test_not_when_it_is_off_or_there_is_no_url(self, model, mocker):
        refresh = mocker.patch.object(sync, "refresh_in_background")
        ensure_gguf_exists(model, "https://x/m.gguf", "T")
        ensure_gguf_exists(model, "", "T", auto_update=True)
        refresh.assert_not_called()

    def test_the_template_turns_it_on_for_both_models(self):
        settings = json.load(open(os.path.join(ROOT, "config", "core.default.json"), encoding="utf-8"))["settings"]
        assert settings["slm_settings"]["auto_update_model"] is True and settings["reply_slm_settings"]["auto_update_model"] is True


class TestPublish:
    @pytest.fixture
    def items(self, tmp_path):
        src, live = tmp_path / "trained.gguf", tmp_path / "live.gguf"
        src.write_bytes(b"retrained")
        live.write_bytes(b"retrained")
        return [(str(src), "me/repo", "m.gguf", str(live))]

    def test_it_uploads_and_records_the_live_copy_as_synced(self, items):
        upload = MagicMock()
        assert publish_models.publish(items, upload, remote_hash=lambda url: "old", log=lambda *_: None) is True
        upload.assert_called_once_with(items[0][0], "me/repo", "m.gguf")
        assert sync.read_record(items[0][3])["remote"] == sha(b"retrained")

    def test_a_file_the_repository_already_has_is_not_uploaded_again(self, items):
        upload = MagicMock()
        assert publish_models.publish(items, upload, remote_hash=lambda url: sha(b"retrained"), log=lambda *_: None) is True
        upload.assert_not_called()

    def test_a_live_copy_that_is_not_the_uploaded_file_is_not_marked(self, items):
        open(items[0][3], "wb").write(b"something else")
        publish_models.publish(items, MagicMock(), remote_hash=lambda url: "old", log=lambda *_: None)
        assert sync.read_record(items[0][3]) == {}

    def test_a_missing_file_uploads_nothing(self, items):
        os.remove(items[0][0])
        upload = MagicMock()
        assert publish_models.publish(items, upload, log=lambda *_: None) is False
        upload.assert_not_called()

    def test_a_failed_upload_is_reported(self, items):
        assert publish_models.publish(items, MagicMock(side_effect=OSError("401")), remote_hash=lambda url: "old", log=lambda *_: None) is False

    def test_a_dry_run_uploads_and_records_nothing(self, items):
        upload = MagicMock()
        assert publish_models.publish(items, upload, remote_hash=lambda url: "old", log=lambda *_: None, dry_run=True) is True
        upload.assert_not_called()
        assert sync.read_record(items[0][3]) == {}

    def test_the_repositories_come_from_the_config_template(self):
        found = {(repo, name) for _, repo, name, _ in publish_models.targets()}
        assert found == {("Kikomlo/jarvis-brain-v2", "jarvis-brain-v2-q4_k_m.gguf"), ("Kikomlo/jarvis-reply-v1", "jarvis-reply-v1-q8_0.gguf")}

    def test_the_benchmark_gates_the_upload(self):
        src = open(os.path.join(ROOT, "training", "tools", "benchmark_slm.py"), encoding="utf-8").read()
        assert "sys.exit(0 if passed_count == total_count else 1)" in src and "return passed, total" in src
