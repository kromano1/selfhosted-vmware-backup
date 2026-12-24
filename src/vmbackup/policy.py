"""Retention and schedule rules. Pure functions, so they are easy to test."""

from __future__ import annotations

import time
from datetime import datetime, timedelta


def keep_points(points: list[dict], policy: dict, now: float | None = None) -> set[str]:
    """Ids to keep: everything of the last days, some of the newest, and one per day, week, month and year for longer.
    The newest point is always kept."""
    pts = sorted(points, key=lambda p: p["created"], reverse=True)
    keep = {p["id"] for p in pts[: max(1, int(policy.get("last", 0)))]}
    since = (now or time.time()) - int(policy.get("days", 0)) * 86400
    keep |= {p["id"] for p in pts if p["created"] >= since}
    rules = {
        "daily": lambda d: d.date(),
        "weekly": lambda d: d.isocalendar()[:2],
        "monthly": lambda d: (d.year, d.month),
        "yearly": lambda d: d.year,
    }
    for name, bucket in rules.items():
        left, seen = int(policy.get(name, 0)), set()
        for p in pts:
            if left <= 0:
                break
            b = bucket(datetime.fromtimestamp(p["created"]))
            if b not in seen:  # newest point in each period
                seen.add(b)
                keep.add(p["id"])
                left -= 1
    return keep


def next_run(schedule: dict, after: float) -> float | None:
    """Next start time in server local time, or None for manual jobs."""
    kind = schedule.get("type", "manual")
    now = datetime.fromtimestamp(after)
    if kind == "interval":
        return after + max(1, int(schedule.get("hours", 24))) * 3600
    if kind != "daily":
        return None
    h, m = (int(x) for x in schedule.get("time", "01:00").split(":"))
    days = set(schedule.get("days") or range(7))  # 0 is Monday
    for i in range(8):
        t = (now + timedelta(days=i)).replace(hour=h, minute=m, second=0, microsecond=0)
        if t.timestamp() > after and t.weekday() in days:
            return t.timestamp()
    return None
