"""Keeps a downloaded SLM in step with the published one (the Hugging Face file `model_url` points at), so a retrain reaches every machine.

At boot, for a model that is already on disk (`ensure_gguf_exists`, setting `auto_update_model`):
  1. `apply_staged`: a newer file fetched on an earlier boot is swapped in, before anything has the model open;
  2. `refresh_in_background`: a thread asks the server for the file's fingerprint (a HEAD, no body) and, only if it changed, downloads it beside the model as
     `<file>.new` for the *next* boot. Nothing blocks the boot and a loaded model is never replaced under the daemon.

A file is only ever replaced if nobody touched it since it was synced: `<file>.sync.json` remembers the published fingerprint and the file's size and
mtime. A model you trained here, copied by hand, or put in with swap_models.py differs from that record, so it is left alone (and `publish_models.py`
re-records it once the file is published). To force a re-download, delete the model file."""
import hashlib
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from typing import Optional

SYNC_SUFFIX, STAGED_SUFFIX = ".sync.json", ".new"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):                  # the first answer carries the fingerprint; the CDN's does not
        return None


def _bare(tag: str) -> str:
    return tag.strip().removeprefix("W/").strip('"')


def remote_fingerprint(url: str, timeout: float = 5.0) -> Optional[str]:
    """The published file's sha256 (Hugging Face sends it as X-Linked-ETag for its big files), else "etag:<ETag>"; None when the server cannot be asked."""
    try:
        request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "cl-core-model-sync"})
        headers = urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout).headers
    except urllib.error.HTTPError as e:                           # a redirect arrives as an "error" once following is off
        if e.code >= 400:
            return None
        headers = e.headers
    except Exception:                                             # noqa: BLE001 -- offline, DNS, timeout: simply no update this time
        return None
    linked, etag = headers.get("X-Linked-ETag"), headers.get("ETag")
    if linked:
        return _bare(linked)
    return "etag:" + _bare(etag) if etag else None


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _stat(path: str) -> dict:
    st = os.stat(path)
    return {"size": st.st_size, "mtime": int(st.st_mtime)}


def read_record(path: str) -> dict:
    try:
        with open(path + SYNC_SUFFIX, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def mark_synced(path: str, remote: str) -> None:
    """Records that `path` is the published file `remote` (its size and mtime are what tell later whether someone changed it)."""
    with open(path + SYNC_SUFFIX, "w", encoding="utf-8") as f:
        json.dump({"remote": remote, **_stat(path)}, f)


def _untouched(path: str, record: dict) -> bool:
    return bool(record) and os.path.isfile(path) and {k: record.get(k) for k in ("size", "mtime")} == _stat(path)


def apply_staged(path: str, log=logging.info) -> bool:
    """Swaps in the file an earlier boot fetched, if the model itself was not changed meanwhile. Call before the model is opened."""
    staged, meta_path = path + STAGED_SUFFIX, path + STAGED_SUFFIX + ".json"
    if not (os.path.isfile(staged) and os.path.isfile(meta_path)):
        return False
    try:
        with open(meta_path, encoding="utf-8") as f:
            remote = json.load(f)["remote"]
        if os.path.isfile(path) and not _untouched(path, read_record(path)):
            log(f"[MODEL SYNC] {os.path.basename(path)} was changed locally since the fetch; the downloaded copy is dropped.")
        else:
            os.replace(staged, path)
            mark_synced(path, remote)
            log(f"[MODEL SYNC] {os.path.basename(path)} updated to the published version.")
            os.remove(meta_path)
            return True
        os.remove(staged)
        os.remove(meta_path)
    except (OSError, ValueError, KeyError) as e:
        log(f"[MODEL SYNC] Could not apply the downloaded {os.path.basename(path)}: {e}")
    return False


def _download(url: str, dest: str) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "cl-core-model-sync"})
    with urllib.request.urlopen(request, timeout=30) as response, open(dest, "wb") as out:
        for block in iter(lambda: response.read(1 << 20), b""):
            out.write(block)


def stage_update(path: str, url: str, timeout: float = 5.0, download=_download, log=logging.info) -> str:
    """One check: "current", "staged" (a newer file now waits for the next boot), "offline", "local-differs", "local-changed" or "failed"."""
    name = os.path.basename(path)
    remote = remote_fingerprint(url, timeout)
    if remote is None:
        return "offline"
    record = read_record(path)
    if record.get("remote") == remote:
        return "current"
    if not record:
        # never synced on this machine: only adopt the file when it is byte for byte the published one
        if not remote.startswith("etag:") and file_sha256(path) == remote:
            mark_synced(path, remote)
            return "current"
        log(f"[MODEL SYNC] {name} is not the published file and has no sync record, so it is kept (delete it to download the published one).")
        return "local-differs"
    if not _untouched(path, record):
        log(f"[MODEL SYNC] {name} was changed here since it was synced (retrained or copied), so the published one is not fetched.")
        return "local-changed"
    staged, meta_path = path + STAGED_SUFFIX, path + STAGED_SUFFIX + ".json"
    try:
        log(f"[MODEL SYNC] A newer {name} is published; downloading it for the next start...")
        download(url, staged + ".part")
        if not remote.startswith("etag:") and file_sha256(staged + ".part") != remote:
            raise ValueError("the download does not match the published hash")
        os.replace(staged + ".part", staged)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"remote": remote}, f)
        log(f"[MODEL SYNC] {name} is ready; it takes effect at the next start.")
        return "staged"
    except Exception as e:                                        # noqa: BLE001 -- a failed fetch must never touch the model in use
        log(f"[MODEL SYNC] Download of {name} failed: {e}")
        for leftover in (staged + ".part",):
            if os.path.exists(leftover):
                os.remove(leftover)
        return "failed"


def refresh_in_background(path: str, url: str) -> threading.Thread:
    def run():
        try:
            stage_update(path, url)
        except Exception as e:                                    # noqa: BLE001
            logging.warning(f"[MODEL SYNC] Check failed: {e}")
    thread = threading.Thread(target=run, name="model-sync", daemon=True)
    thread.start()
    return thread
