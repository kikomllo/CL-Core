"""What a spoken "open the X" / "close the X" names: a dashboard window, or else an app on the computer.

The daemon turns the words into one canonical window key here (the key is also what is spoken back: "Opening the to-do list."), so the page
(web/js/ui-control-model.js) only knows the keys. A name that is not a dashboard
window is not an error: "open discord" falls through to the app launcher (`terminal.open`)."""
import re

# canonical key -> the ways of saying it (lower case, no punctuation)
WINDOW_ALIASES = {
    "music": ("media", "music", "media controls", "media player", "player", "media widget", "music widget", "music player"),
    "lights": ("lights", "light", "smart lights", "light control", "lights widget", "lighting", "lamps"),
    "reminders": ("reminders", "reminder", "reminders widget"),
    "to-do list": ("todo", "to do", "to do list", "todo list", "to dos", "tasks", "task list", "my tasks", "my todo list", "my to do list"),
    "notes": ("notes", "note", "quick notes", "notepad", "notes widget"),
    "settings": ("settings", "setting", "preferences", "config", "configuration", "settings widget"),
    "updates": ("updates", "update", "system updates", "updater", "updates widget"),
    "claude": ("claude", "claude chat", "chat", "claude window", "claude code"),
    "logs": ("logs", "log", "live logs", "debug logs", "debug", "logging", "console logs", "log viewer"),
    "spotify browser": ("spotify browser", "spotify library", "spotify search", "playlists", "my playlists", "playlist browser", "music browser", "spotify playlists"),
    "calendar": ("calendar", "my calendar", "agenda", "calendar drawer"),
}

# a spoken name -> its key, built once
_LOOKUP = {alias: key for key, aliases in WINDOW_ALIASES.items() for alias in aliases}
_FILLER = re.compile(r"\b(?:the|my|a|an|window|widget|panel|please|tab|page|app)\b")


def _clean(text: str) -> str:
    text = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower().replace("-", " "))
    return re.sub(r"\s+", " ", text).strip()


def window_key(name: str):
    """The dashboard window a spoken name stands for ("the to-do list window" -> "todo"), or None when it names something else (an app, a folder)."""
    cleaned = _clean(name)
    if cleaned in _LOOKUP:
        return _LOOKUP[cleaned]
    stripped = re.sub(r"\s+", " ", _FILLER.sub(" ", cleaned)).strip()
    return _LOOKUP.get(stripped)
