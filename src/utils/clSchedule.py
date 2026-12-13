"""One timed on/off rule (settings.automation_settings.schedules), shared by the automation engine that fires it and the web
settings that store it, so both agree on what a valid rule is. Pure: no I/O."""
import re
from typing import Optional

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_GRACE_MIN = 10            # a schedule missed (machine off or asleep) still fires this long after its time, never later
MAX_ON_CAP_MIN = 720
MAX_RULES = 100


def _int_in(value, low: int, high: int) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        return None
    return int(value)


def clean_schedule(raw, index: int = 0) -> Optional[dict]:
    """One schedule rule with its types checked, or None when it cannot work (no valid time, no targets, no on/off)."""
    if not isinstance(raw, dict):
        return None
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(raw.get("time", "")).strip())
    targets = [t.strip() for t in raw.get("targets", []) if isinstance(t, str) and t.strip()] if isinstance(raw.get("targets"), list) else []
    action = raw.get("action")
    if not m or not targets or action not in ("on", "off"):
        return None
    days = [d for d in (str(x).lower()[:3] for x in raw.get("days", DAYS)) if d in DAYS] if isinstance(raw.get("days", DAYS), list) else list(DAYS)
    grace = _int_in(raw.get("grace_minutes"), 0, 24 * 60)
    max_on = _int_in(raw.get("max_on_minutes"), 1, MAX_ON_CAP_MIN)
    lum = _int_in(raw.get("lum"), 0, 100)
    return {
        "id": str(raw.get("id") or f"schedule-{index}"),
        "name": str(raw.get("name") or ""),
        "enabled": raw.get("enabled") is not False,
        "minute": int(m.group(1)) * 60 + int(m.group(2)),
        "days": days or list(DAYS),
        "targets": targets,
        "action": action,
        "color": raw["color"].strip() if isinstance(raw.get("color"), str) and raw["color"].strip() else None,
        "lum": lum,
        "max_on_minutes": max_on,
        "grace_minutes": DEFAULT_GRACE_MIN if grace is None else grace,
    }


def stored(rule: dict) -> dict:
    """A cleaned rule in the shape core.json keeps (the time as "HH:MM"), what the dashboard reads and writes."""
    return {"id": rule["id"], "name": rule["name"], "enabled": rule["enabled"], "time": f"{rule['minute'] // 60:02d}:{rule['minute'] % 60:02d}",
            "days": rule["days"], "targets": rule["targets"], "action": rule["action"], "color": rule["color"], "lum": rule["lum"],
            "max_on_minutes": rule["max_on_minutes"], "grace_minutes": rule["grace_minutes"]}


def clean_list(raw) -> list:
    """Every usable rule of a raw list, cleaned, with unique ids (a repeated id gets "-b"): what the engine runs and the page shows."""
    out, seen = [], set()
    for i, r in enumerate(raw if isinstance(raw, list) else []):
        rule = clean_schedule(r, i)
        if not rule:
            continue
        while rule["id"] in seen:                    # two rules with one id would share their "already fired today"
            rule["id"] += "-b"
        seen.add(rule["id"])
        out.append(rule)
    return out
