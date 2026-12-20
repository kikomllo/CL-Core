"""publish_models.py - upload the freshly trained GGUFs to Hugging Face, so every machine's ecosystem picks them up at its next start.

    python training/tools/publish_models.py --benchmark     # the normal use: benchmark the action model first, publish only if every case passes
    python training/tools/publish_models.py --dry-run       # shows what would be uploaded, uploads nothing

Needs a Hugging Face **write** token in the HF_TOKEN environment variable (or in the repo's .env): huggingface.co/settings/tokens. The repositories are the
ones `model_url` names in config/core.default.json (so there is one place to change them); they are created, public, if they do not exist yet. A file the
repository already has (same sha256) is not uploaded again. Afterwards the live copy in models/ is recorded as synced, so this machine does not fetch what it
just published. The other machines fetch the new file in the background at their next start (src/nlp/clModelSync.py, setting `auto_update_model`)."""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from nlp import clModelSync  # noqa: E402

# trained file -> the settings block in core.default.json whose model_url it replaces
TRAINED = {"training/jarvis-brain-v2/jarvis-brain-v2-q4_k_m.gguf": "slm_settings",
           "training/jarvis-reply-v1/jarvis-reply-v1-q8_0.gguf": "reply_slm_settings"}
URL = re.compile(r"https://huggingface\.co/(?P<repo>[^/]+/[^/]+)/resolve/(?P<rev>[^/]+)/(?P<file>.+)$")


def targets(root: str = ROOT) -> list:
    """[(local trained file, repo id, file name in the repo, live copy in models/)] from core.default.json."""
    with open(os.path.join(root, "config", "core.default.json"), encoding="utf-8") as f:
        settings = json.load(f)["settings"]
    out = []
    for src, block in TRAINED.items():
        m = URL.match(settings[block]["model_url"])
        if not m:
            raise ValueError(f"{block}.model_url is not a Hugging Face resolve link: {settings[block]['model_url']}")
        out.append((os.path.join(root, src), m["repo"], m["file"], os.path.join(root, settings[block]["model_path"])))
    return out


def publish(items: list, upload, remote_hash=clModelSync.remote_fingerprint, log=print, dry_run: bool = False) -> bool:
    """Uploads each file the repository does not already have. `upload(path, repo, name)` does the transfer. False if a file is missing or an upload fails."""
    for path, _repo, _name, _live in items:
        if not os.path.isfile(path):
            log(f"missing {path}: nothing was uploaded")
            return False
    for path, repo, name, live in items:
        digest = clModelSync.file_sha256(path)
        if remote_hash(f"https://huggingface.co/{repo}/resolve/main/{name}") == digest:
            log(f"{repo}/{name} is already published (same sha256)")
        elif dry_run:
            log(f"would upload {path} -> {repo}/{name}")
            continue
        else:
            log(f"uploading {path} -> {repo}/{name} ...")
            try:
                upload(path, repo, name)
            except Exception as e:                                # noqa: BLE001
                log(f"upload failed: {e}")
                return False
        if not dry_run and os.path.isfile(live) and clModelSync.file_sha256(live) == digest:
            clModelSync.mark_synced(live, digest)                 # this machine is already on the published file
    return True


def hf_upload(path: str, repo: str, name: str) -> None:
    from huggingface_hub import HfApi
    api = HfApi(token=os.environ.get("HF_TOKEN"))
    api.create_repo(repo, exist_ok=True)
    api.upload_file(path_or_fileobj=path, path_in_repo=name, repo_id=repo, commit_message=f"Retrained {name}")


def benchmark_passes(model: str) -> bool:
    return subprocess.run([sys.executable, os.path.join(ROOT, "training", "tools", "benchmark_slm.py"), "--model", model], cwd=ROOT).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload the trained GGUFs to Hugging Face.")
    parser.add_argument("--benchmark", action="store_true", help="run benchmark_slm.py on the action model first; publish only if every case passes")
    parser.add_argument("--dry-run", action="store_true", help="list what would be uploaded and upload nothing")
    args = parser.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(ROOT, ".env"))
    except ImportError:
        pass
    items = targets()
    if not args.dry_run and not os.environ.get("HF_TOKEN"):
        print("HF_TOKEN is not set: create a write token at huggingface.co/settings/tokens and put HF_TOKEN=... in the environment or the repo's .env")
        return 2
    if args.benchmark and not args.dry_run and not benchmark_passes(items[0][0]):
        print("The benchmark has failing cases: nothing was uploaded.")
        return 1
    return 0 if publish(items, hf_upload, dry_run=args.dry_run) else 1


if __name__ == "__main__":
    sys.exit(main())
