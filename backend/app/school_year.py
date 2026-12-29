from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except ZoneInfoNotFoundError:
    VN_TZ = timezone(timedelta(hours=7))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _to_vn_date(dt: datetime) -> date:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VN_TZ).date()


def current_school_year(today: date | None = None) -> str:
    if today is None:
        ref = _to_vn_date(_now())
    elif isinstance(today, datetime):
        ref = _to_vn_date(today)
    else:
        ref = today
    start = ref.year if ref.month >= 8 else ref.year - 1
    return f"{start}-{start + 1}"
