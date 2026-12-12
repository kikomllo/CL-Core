"""The Claude context (CLAUDE.md, the per-folder CLAUDE.md files, docs/context/*.md) must not name things that no longer exist.

Checked: every file path / file name written in backticks exists in the repo, every `jarvis/...` MQTT topic appears in the code,
and every docs/context/*.md is reachable from the CLAUDE.md topic table. Things that are meant to be missing (runtime state, gitignored
folders, planned files) are listed in the allowances below with the reason; add to them only for those cases.
"""
import os
import re

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DOCS = ["CLAUDE.md", "training/CLAUDE.md", "web/CLAUDE.md", "shell/CLAUDE.md"] + [f"docs/context/{f}" for f in sorted(os.listdir(os.path.join(ROOT, "docs", "context"))) if f.endswith(".md")]

SKIP_DIRS = {"node_modules", ".git", ".venv", "__pycache__", "models", "outputs", "vendor", "unsloth_compiled_cache"}
CODE_DIRS = ("src", "web", "shell", "config", "tests")
CODE_EXT = (".py", ".js", ".json", ".css", ".html", ".gbnf", ".sh", ".md")
FILE_EXT = (".py", ".js", ".json", ".css", ".html", ".gbnf", ".sh", ".md", ".svg", ".wav", ".mp3", ".onnx", ".txt", ".jsonl")

# Not in the repo on purpose: runtime state, gitignored folders, per-machine files, other machines' paths.
RUNTIME_PREFIXES = ("data/", "models/", "outputs/", "logs/", "assets/tts_cache/", "assets/ryan/", "training/data/", "training/.venv", "~/", "/", "C:",
                    "node_modules/", ".venv", "web/vendor/", "<", "%")
RUNTIME_NAMES = {"core.json", "devices.json", "latest_run.log", "ui_state.json", "shell_state.json", "paired_device.json", "room_baseline.json",
                 "claude_chat_sessions.json", "claude_stall.txt", "bridge_settings.json", "bridge_prompt.txt", "chat_settings.json", "chat_prompt.txt",
                 "voiceprint.old.npz", "metadata.csv", "ranking.txt", "flagged.json", "STOP", ".credentials.json", "barge_in_state.json",
                 "jarvis_ai_review.txt", "hci_python", "hey_jarvis.onnx", "kokoro-v1.0.int8.onnx", "actor_voice.onnx", "ultron_voice.onnx",
                 "ultron_voice_e275.onnx", "actor_voice_v1.onnx", "piper_voice_dataset.zip", "silero_vad.onnx", "intents_schema.json",
                 "CLAUDE.local.md", ".env", "latest.log", "build_monotonic_align.sh", "flag_NNN.wav", "run_module.py"}
PLANNED = {"src/clGoogleCalendar.py", "docs/context/ultron.md", "docs/context/devices.md", "clGoogleCalendar.py"}
TOPIC_ALLOW = {"jarvis/#", "jarvis/+"}


def _walk(dirs):
    for d in dirs:
        base = os.path.join(ROOT, d)
        for dp, dn, fn in os.walk(base):
            dn[:] = [x for x in dn if x not in SKIP_DIRS]
            for f in fn:
                yield os.path.join(dp, f)


@pytest.fixture(scope="module")
def repo():
    names, paths = set(), set()
    for p in list(_walk(["src", "web", "shell", "config", "tests", "docs", "assets", "training/tools", ".agents", ".claude"]))\
            + [os.path.join(ROOT, d, f) for d in ("", "training", "training/data") for f in os.listdir(os.path.join(ROOT, d)) if os.path.isfile(os.path.join(ROOT, d, f))]:
        rel = os.path.relpath(p, ROOT).replace("\\", "/")
        paths.add(rel)
        names.add(os.path.basename(p))
    return names, paths


@pytest.fixture(scope="module")
def code_text():
    chunks = []
    for p in _walk(CODE_DIRS):
        if p.endswith(CODE_EXT[:-1]):
            try:
                with open(p, encoding="utf-8", errors="ignore") as f:
                    chunks.append(f.read())
            except OSError:
                pass
    for f in ("boot.py", "clJarvis.py"):
        with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
            chunks.append(fh.read())
    return "\n".join(chunks)


def _tokens(doc):
    with open(os.path.join(ROOT, doc), encoding="utf-8") as f:
        text = f.read()
    return set(re.findall(r"`([^`\n]{2,120})`", text))


def _looks_like_file(tok):
    if any(c in tok for c in " *{}[]()<>=|,;:#$\"'\\") or tok.startswith(("--", "http")):
        return False
    return tok.endswith(FILE_EXT) and not tok.startswith(".") or tok.startswith(".") and tok.endswith(FILE_EXT) and "/" in tok


@pytest.mark.parametrize("doc", DOCS)
def test_files_named_in_the_docs_exist(doc, repo):
    names, paths = repo
    missing = []
    for tok in sorted(_tokens(doc)):
        if not _looks_like_file(tok) or tok in PLANNED:
            continue
        if tok.startswith(RUNTIME_PREFIXES) or os.path.basename(tok) in RUNTIME_NAMES:
            continue
        if "/" in tok:
            if tok in paths or any(p.endswith("/" + tok) for p in paths):
                continue
        elif tok in names:
            continue
        missing.append(tok)
    assert not missing, f"{doc} names files that do not exist: {missing}"


@pytest.mark.parametrize("doc", DOCS)
def test_mqtt_topics_named_in_the_docs_exist_in_the_code(doc, code_text):
    missing = []
    for tok in sorted(_tokens(doc)):
        for topic in re.findall(r"jarvis/[A-Za-z0-9_/{}+#*\-]+", tok):
            topic = topic.rstrip("/")
            if topic in TOPIC_ALLOW or any(c in topic for c in "{}*+#"):
                continue
            if topic not in code_text:
                missing.append(topic)
    assert not sorted(set(missing)), f"{doc} names MQTT topics that no code mentions: {sorted(set(missing))}"


def test_every_context_doc_is_in_the_claude_md_table():
    with open(os.path.join(ROOT, "CLAUDE.md"), encoding="utf-8") as f:
        router = f.read()
    orphans = [d for d in DOCS if d.startswith("docs/context/") and d not in router]
    assert not orphans, f"not listed in CLAUDE.md's topic table: {orphans}"
