"""观测记录只在展示时转为北京时间，查询参数和原始 JSON 保持接口格式。"""
from datetime import datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))


def display_time(value):
    if not value:
        return ""
    try:
        instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if instant.tzinfo is None:
        return str(value)
    return instant.astimezone(BEIJING).isoformat()
