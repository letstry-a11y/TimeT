"""Normalize a dictated Beijing time interval without changing its activity or date."""
import re

NUM = r"(?:[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,4})"
SPOKEN = rf"{NUM}\s*[点时]\s*(?:(?:半|一刻|三刻)|(?:{NUM}\s*分?))?"
CLOCK = rf"(?:\d{{1,2}}[:：]\d{{2}}|{SPOKEN})"
PERIOD = r"早上|上午|中午|下午|傍晚|晚上|凌晨"
DAY = r"(?:今天|今日|昨天|昨日|明天|\d{4}-\d{2}-\d{2})"
PREFIX = rf"(?P<prefix>(?:{DAY}\s*)?(?:时间记录|记录(?:一下)?(?:时间)?|补录|时间计划|计划|安排)?[\s：:]*(?:{DAY}\s*)?)"
RANGE = re.compile(PREFIX + rf"(?P<a_period>{PERIOD})?\s*(?P<a>{CLOCK})\s*[-–—~～到至]\s*"
                   rf"(?P<b_period>{PERIOD})?\s*(?P<b>{CLOCK})\s*[,，、]?\s*(?P<rest>.+)")
DIGITS = {c: str(d) for d, c in enumerate("零一二三四五六七八九")}
DIGITS.update({"〇": "0", "两": "2"})


def number(value):
    if value.isascii() and value.isdigit():
        return int(value)
    if "十" in value:
        parts = value.split("十")
        if len(parts) != 2:
            return None
        tens = DIGITS.get(parts[0], "1" if not parts[0] else None)
        units = DIGITS.get(parts[1], "0" if not parts[1] else None)
        return int(tens) * 10 + int(units) if tens is not None and units is not None else None
    if all(c in DIGITS for c in value):
        return int("".join(DIGITS[c] for c in value))
    return None


def clock_value(raw, period, explicit_period):
    value = re.sub(r"\s+", "", raw).replace("：", ":")
    if ":" in value:
        hour, minute = map(int, value.split(":"))
    else:
        match = re.fullmatch(rf"({NUM})[点时](.*)", value)
        hour = number(match[1])
        remaining = match[2].removesuffix("分")
        minute = {"": 0, "半": 30, "一刻": 15, "三刻": 45}.get(remaining)
        if minute is None:
            minute = number(remaining)
    if hour is None or minute is None or minute > 59 or hour > 24 or (hour == 24 and minute):
        return None
    if period in ("下午", "傍晚", "晚上", "中午") and hour < 12:
        if explicit_period and period == "中午" and not 1 <= hour <= 3:
            return None
        hour += 12
    elif period == "凌晨" and hour == 12:
        hour = 0
    elif explicit_period and period in ("上午", "早上", "凌晨") and hour > 12:
        return None
    elif period == "晚上" and hour == 12:
        # 晚上十二点 may refer to the following day.
        return None
    return f"{hour:02d}:{minute:02d}"


def normalize(text):
    match = RANGE.fullmatch(text)
    if not match or not any(part in text for part in ("点", "时", "早上", "上午", "中午", "下午", "傍晚", "晚上", "凌晨")):
        return text
    if not (match["a_period"] or match["b_period"]) and ":" not in match["a"].replace("：", ":"):
        # "八点" by itself doesn't identify morning or evening.
        return text
    first = clock_value(match["a"], match["a_period"], bool(match["a_period"]))
    last = clock_value(match["b"], match["b_period"] or match["a_period"], bool(match["b_period"]))
    if first is None or last is None:
        return text
    activity = re.sub(r"^(?:这段(?:时间|期间)|这期间|所做的工作|主要做的|主要|我)(?:做的)?(?:是|在)?\s*", "", match["rest"].strip())
    prefix = match["prefix"].replace("记录一下", "记录")
    return f"{prefix}{first}–{last} {activity}"
