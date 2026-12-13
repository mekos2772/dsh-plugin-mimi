"""Small, explicit local-command grammar; unrelated chat is never intercepted."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class CompanionCommand:
    kind: str
    minutes: int = 0
    text: str = ""
    due_at: float = 0.0
    enabled: bool = False


def _number(value: str) -> int:
    if value.isascii() and value.isdecimal():
        return int(value)
    digits = dict(zip("零一二三四五六七八九两", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2)))
    total = digit = 0
    for char in value:
        if char in digits:
            digit = digits[char]
        elif char in ("十", "百"):
            total += (digit or 1) * (10 if char == "十" else 100)
            digit = 0
        else:
            raise ValueError("请用数字填写时长，例如 25 分钟。")
    return total + digit


DIGIT = r"[一二三四五六七八九两]"
# Do not silently read 二五 as 五, or let a mixed form like 1十 raise in chat.
TENS = rf"{DIGIT}?十{DIGIT}?"
NUMBER = rf"(?:[0-9]{{1,6}}|零{DIGIT}?|{DIGIT}百(?:零{DIGIT}|{DIGIT}十{DIGIT}?)?|{TENS}|{DIGIT})"
DURATION = rf"(?:半\s*个?小时|{NUMBER}\s*(?:分钟?|个?半?小时|小时半|天)|半天)"


def _duration_minutes(value: str) -> int:
    amount = re.match(NUMBER, value)
    count = _number(amount[0]) if amount else 0
    unit = 1440 if value.endswith("天") else 60 if "小时" in value else 1
    return count * unit + (unit // 2 if "半" in value else 0)


def _clock_hour(hour: int, period: str | None) -> int:
    if not period:
        return hour
    if period in ("下午", "晚上") and 1 <= hour <= 11:
        return hour + 12
    if period == "中午" and hour in (11, 12, 1, 2):
        return hour if hour >= 11 else hour + 12
    if period in ("凌晨", "早上", "上午") and 0 <= hour <= 11:
        return hour
    raise ValueError("ambiguous clock time")


def parse_command(text: str, *, now: float, default_minutes: int = 25) -> CompanionCommand | None:
    value = unicodedata.normalize("NFKC", text).strip().rstrip("。！! ")
    simple = {
        "专注": "focus_start", "开始专注": "focus_start",
        "暂停专注": "focus_pause", "暂停计时": "focus_pause",
        "继续专注": "focus_resume", "继续计时": "focus_resume",
        "取消专注": "focus_cancel", "结束专注": "focus_cancel",
        "取消休息": "focus_cancel", "结束休息": "focus_cancel",
        "专注状态": "status", "还有多久": "status",
        "查看提醒": "show", "提醒列表": "show",
        "查看通知": "show_notices", "最近通知": "show_notices",
        "休息一下": "break_start",
    }
    if value in simple:
        kind = simple[value]
        return CompanionCommand(kind, minutes=5 if kind == "break_start" else default_minutes)
    if value in ("开启勿扰", "打开勿扰", "勿扰模式", "勿扰"):
        return CompanionCommand("quiet", enabled=True)
    if value in ("关闭勿扰", "取消勿扰"):
        return CompanionCommand("quiet", enabled=False)

    match = re.fullmatch(
        rf"(?:陪我|开始)?\s*(专注|休息)\s*({DURATION})", value,
    )
    if match:
        minutes = _duration_minutes(match[2])
        if not 1 <= minutes <= 240:
            return CompanionCommand("error", text="计时请设为 1–240 分钟的整数。")
        return CompanionCommand("focus_start" if match[1] == "专注" else "break_start", minutes)

    match = re.fullmatch(rf"({DURATION})\s*后\s*提醒我\s*(.+)", value)
    if match:
        seconds = _duration_minutes(match[1]) * 60
        if not 60 <= seconds <= 366 * 86400:
            return CompanionCommand("error", text="提醒时间请设在 1 分钟至 366 天以内。")
        return CompanionCommand("reminder_add", text=match[2].strip(), due_at=now + seconds)

    match = re.fullmatch(
        r"(今天|明天|后天|\d{4}-\d{1,2}-\d{1,2})?\s*(凌晨|早上|上午|中午|下午|晚上)?\s*"
        rf"(?:(\d{{1,2}}):(\d{{2}})|({NUMBER})\s*点\s*(半|{NUMBER}分?)?)\s*提醒我\s*(.+)",
        value,
    )
    if match:
        try:
            local_now = datetime.fromtimestamp(now)
            day_text = match[1]
            hour = _clock_hour(_number(match[3] or match[5]), match[2])
            minute_text = match[4] or match[6] or "0"
            minute = 30 if minute_text == "半" else _number(minute_text.rstrip("分"))
            if day_text and day_text not in ("今天", "明天", "后天"):
                day = datetime.strptime(day_text, "%Y-%m-%d").date()
            else:
                day = (local_now + timedelta(days={None: 0, "今天": 0, "明天": 1, "后天": 2}[day_text])).date()
            due = datetime.combine(day, datetime.min.time()).replace(
                hour=hour, minute=minute,
            )
            if day_text is None and due <= local_now:
                due += timedelta(days=1)
            if datetime.fromtimestamp(due.timestamp()) != due:
                raise ValueError("nonexistent local time")
            if due.timestamp() <= now:
                return CompanionCommand("error", text="这个时间已经过去啦，请填写将来的日期和时间。")
            return CompanionCommand("reminder_add", text=match[7].strip(), due_at=due.timestamp())
        except (ValueError, OverflowError, OSError):
            return CompanionCommand("error", text="日期或时间不正确，例如：明天 18:00 提醒我下班。")

    match = re.fullmatch(r"取消提醒\s+(.+)", value)
    if match:
        return CompanionCommand("reminder_cancel", text=match[1].strip())
    # Only unmistakable local requests get a clarification. An ordinary
    # conversation about reminders/focus still belongs to the chat session.
    if re.match(r"^(?:陪我|开始)?\s*(?:专注|休息)\s*[-\d零一二三四五六七八九十百两半]", value):
        return CompanionCommand("error", text="请填写完整时长，例如：陪我专注 25 分钟（1–240 分钟）。")
    if (
        value.startswith("提醒我")
        or re.match(r"^(?:今天|明天|后天|凌晨|早上|上午|中午|下午|晚上|周[一二三四五六日天]).*提醒我", value)
        or re.match(rf"^-?(?:{NUMBER}|半).*(?:后|点|:\d*)\s*提醒我", value)
    ):
        return CompanionCommand(
            "error", text="请补充明确时间和事项，例如：20 分钟后提醒我喝水，或明天 18:00 提醒我下班。",
        )
    return None
