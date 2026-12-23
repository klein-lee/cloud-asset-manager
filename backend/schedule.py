"""Daily calendar schedule in Beijing time; durable slots prevent duplicate starts."""
from datetime import datetime, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))

def mode(settings):
    return settings.get("schedule_mode") or ("interval" if int(settings.get("interval", 6)) > 0 else "off")

def daily_slot(settings, utc_now):
    """Return today's due slot, or None. No backlog from earlier calendar days."""
    if mode(settings) != "daily":
        return None
    local = utc_now.astimezone(BEIJING)
    hour, minute = map(int, settings.get("daily_time", "09:00").split(":"))
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local < due:
        return None
    anchor = settings.get("schedule_effective_at")
    if anchor and due < datetime.fromisoformat(anchor):
        return None
    slot = due.date().isoformat()
    return slot if settings.get("last_daily_date") != slot else None

def public(settings):
    return {"interval":int(settings.get("interval",6)), "schedule_mode":mode(settings),
            "daily_time":settings.get("daily_time","09:00"), "timezone":"Asia/Shanghai"}
