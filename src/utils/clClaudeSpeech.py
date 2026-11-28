"""What a Claude answer sounds like: markdown turned into something worth reading aloud, and the speak message the TTS and the daemon expect.
Shared by the terminal bridge (clClaudeBridge.py) and the chat service (clClaudeChat.py)."""
import re
from typing import Optional

MAX_SPOKEN_CHARS = 800


def speakable_text(raw: str) -> str:
    """Turns a markdown answer into something worth reading aloud: code, tables
    and URLs stay on screen, formatting marks are dropped, length is capped."""
    text = re.sub(r"```.*?```", " ", raw, flags=re.S)
    had_code = text != raw
    text = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("|"))
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^\s{0,3}(#{1,6}|[-*+]|\d+\.)\s+", "", text, flags=re.M)
    text = re.sub(r"[*`~]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return "The details are on screen." if had_code else ""
    if len(text) > MAX_SPOKEN_CHARS:
        cut = text[:MAX_SPOKEN_CHARS]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = cut[:end + 1] if end > MAX_SPOKEN_CHARS // 2 else cut[:cut.rfind(" ")]
    return text


def speech_payload(raw: str) -> Optional[dict]:
    """The message for jarvis/sys/speak, or None when there is nothing worth saying. A trailing question re-opens the mic (the daemon's claude_reply
    context) so the user can just answer. Deliberately not ignore_silent: silent mode mutes this too."""
    spoken = speakable_text(raw)
    if not spoken:
        return None
    return {"text": spoken, "claude_session": True, "request_reply": spoken.endswith("?")}
