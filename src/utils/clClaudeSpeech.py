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


# The chat is told to end every answer with one line "[say] <one short sentence>": only that line is read aloud, the answer stays on screen.
SAY_LINE = re.compile(r"(?im)^[ \t]*\[say\][ \t]*(.*?)[ \t]*$")
FALLBACK_CHARS = 180             # no [say] line: the start of the answer, no more than this


def find_say(raw: str) -> Optional[str]:
    """The text of the last "[say] ..." line in an answer, or None."""
    found = [m.strip() for m in SAY_LINE.findall(raw or "") if m.strip()]
    return found[-1] if found else None


def hide_say(raw: str) -> str:
    """The answer without its "[say] ..." line, also while the line is still being written (a half "[sa" at the end is not shown either)."""
    raw = raw or ""
    text = re.sub(r"(?im)\n?^[ \t]*\[say\].*$", "", raw)
    text = re.sub(r"\n?[ \t]*\[(?:s(?:a(?:y)?)?)?$", "", text)
    return text.rstrip() if text != raw else text          # what the line leaves behind is blank lines


def short_spoken(raw: str, limit: int = FALLBACK_CHARS) -> str:
    """The start of an answer, as speech, ending at a sentence if it can."""
    text = speakable_text(raw)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > limit // 3 else cut[:cut.rfind(" ")]


def summary_payload(say: Optional[str], last: str = "") -> Optional[dict]:
    """The message for jarvis/sys/speak for a finished turn of the chat: the [say] sentence, or the start of the last thing Claude wrote."""
    text = (say or "").strip()
    text = speakable_text(text)[:240] if text else short_spoken(last)
    if not text:
        return None
    return {"text": text, "claude_session": True, "request_reply": text.endswith("?")}


def speech_payload(raw: str) -> Optional[dict]:
    """The message for jarvis/sys/speak, or None when there is nothing worth saying. A trailing question re-opens the mic (the daemon's claude_reply
    context) so the user can just answer. Deliberately not ignore_silent: silent mode mutes this too."""
    spoken = speakable_text(raw)
    if not spoken:
        return None
    return {"text": spoken, "claude_session": True, "request_reply": spoken.endswith("?")}
