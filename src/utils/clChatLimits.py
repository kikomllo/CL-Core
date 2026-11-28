"""The account's usage limits (the 5-hour window and the weekly one), as the Claude CLI reports them. They belong to the account, not to a tab.

Two sources: the `rate_limit_event` that comes with a turn ({"rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization", "resetsAt", "status"}, ...}}},
`status` "allowed" while there is room), and the error a turn ends with when the limit is hit ("You've hit your 5-hour limit · resets 5:50am"), which names the
window and when it resets. The page keeps the latest word on each window and stops believing it once its reset time has passed. Pure."""
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

WINDOWS = ("five_hour", "seven_day")
_HIT = re.compile(r"hit your\s+(?:(?P<kind>5[- ]?hour|five[- ]?hour|weekly|week|7[- ]?day|seven[- ]?day)\s+)?limit", re.I)
_RESETS = re.compile(r"resets?\s+(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)", re.I)


def from_event(ev: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The windows a `rate_limit_event` talks about: {window: {"utilization", "resetsAt", "status"}}."""
    windows = ((ev.get("rate_limit_info") or {}).get("unifiedWindows")) or {}
    out = {}
    for name in WINDOWS:
        w = windows.get(name)
        if isinstance(w, dict) and ("utilization" in w or "status" in w):
            out[name] = {"utilization": w.get("utilization"), "resetsAt": w.get("resetsAt"), "status": w.get("status") or "allowed"}
    return out


def _next_clock_time(hour: int, minute: int, meridiem: str, now: float) -> Optional[float]:
    hour = hour % 12 + (12 if meridiem.lower() == "pm" else 0)
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    at = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at.timestamp() <= now:
        at += timedelta(days=1)
    return at.timestamp()


def from_error(text: Any, now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """The window a "you've hit your limit" error is about, as rejected (with its reset time when the message gives one). {} for any other text."""
    if not isinstance(text, str):
        return {}
    hit = _HIT.search(text)
    if not hit:
        return {}
    kind = (hit.group("kind") or "").lower()
    window = "seven_day" if kind.startswith(("week", "7", "seven")) else "five_hour"
    resets = None
    m = _RESETS.search(text)
    if m:
        resets = _next_clock_time(int(m.group("h")), int(m.group("m") or 0), m.group("ap"), time.time() if now is None else now)
    return {window: {"utilization": 1.0, "resetsAt": int(resets) if resets else None, "status": "rejected"}}


def merge(limits: Dict[str, Any], update: Dict[str, Any]) -> bool:
    """Puts `update` into `limits`; True when something changed."""
    changed = False
    for name, window in update.items():
        if limits.get(name) != window:
            limits[name] = window
            changed = True
    return changed
