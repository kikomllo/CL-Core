"""swap_models.py - put the freshly trained GGUFs into models/ (with a backup), once the daemon has released the old ones.

    python training/tools/swap_models.py --stop     # stops the ecosystem first (jarvis/sys/manager shutdown), then swaps
    python training/tools/swap_models.py            # the ecosystem is already stopped (or the daemon was disabled)
then `python boot.py`.

The two files keep their names, so config/core.json and benchmark_slm.py need no change. The old ones go to models/backup_before_<tag>/ first. On Windows the
daemon holds the files open (memory-mapped) for as long as it runs, so the swap waits for it to let go. The outcome is also appended to training/swap_models_log.txt."""
import argparse
import json
import os
import shutil
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FILES = {"training/jarvis-brain-v2/jarvis-brain-v2-q4_k_m.gguf": "jarvis-brain-v2-q4_k_m.gguf",
         "training/jarvis-reply-v1/jarvis-reply-v1-q8_0.gguf": "jarvis-reply-v1-q8_0.gguf"}


def swap(root: str, files: dict, tag: str, wait_s: float = 300.0, log=print, poll_s: float = 1.0) -> bool:
    """Back up each live file, then replace it with the new one. False (and nothing half-done) if a source is missing or a live file never frees up."""
    models = os.path.join(root, "models")
    for src in files:
        if not os.path.isfile(os.path.join(root, src)):
            log(f"missing {src}: nothing was changed")
            return False
    backup = os.path.join(models, f"backup_before_{tag}")
    os.makedirs(backup, exist_ok=True)
    for src, name in files.items():
        live = os.path.join(models, name)
        if os.path.isfile(live) and not os.path.isfile(os.path.join(backup, name)):
            shutil.copy2(live, os.path.join(backup, name))
            log(f"backed up {name} -> {os.path.relpath(backup, root)}")
    deadline = time.time() + wait_s
    announced = False
    for src, name in files.items():
        live, new = os.path.join(models, name), os.path.join(root, src)
        while True:
            try:
                tmp = live + ".new"
                shutil.copy2(new, tmp)
                os.replace(tmp, live)                    # fails while the daemon still has the old file open on Windows
                log(f"replaced {name}")
                break
            except OSError:
                if os.path.exists(live + ".new"):
                    try: os.remove(live + ".new")
                    except OSError: pass
                if time.time() > deadline:
                    log(f"{name} is still in use after {wait_s:.0f} s: stop the daemon (python boot.py restarts everything afterwards)")
                    return False
                if not announced:
                    log("waiting for the daemon to release the models")
                    announced = True
                time.sleep(poll_s)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--stop", action="store_true", help="ask the supervisor to shut the whole ecosystem down first")
    ap.add_argument("--tag", default="voice_coverage", help="name of the backup folder: models/backup_before_<tag>")
    ap.add_argument("--wait", type=float, default=300.0, help="seconds to wait for the daemon to let go of the files")
    args = ap.parse_args()
    logfile = os.path.join(ROOT, "training", "swap_models_log.txt")

    def log(msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line)
        with open(logfile, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    if args.stop:
        import paho.mqtt.publish as publish
        publish.single("jarvis/sys/manager", json.dumps({"action": "shutdown"}), hostname="localhost")
        log("asked the supervisor to shut the ecosystem down")
    ok = swap(ROOT, FILES, args.tag, args.wait, log)
    log("done: now run `python boot.py`" if ok else "NOT swapped")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
