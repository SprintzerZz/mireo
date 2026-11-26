from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

SHANGHAI_TZ = timezone(timedelta(hours=8))

_TRAIN_NO_RE = re.compile(r"(?<![A-Za-z0-9])([GDCZTKYL]\d{1,5})(?!\d)\s*次?", re.IGNORECASE)
_FULL_DATE_RE = re.compile(r"(20\d{2})[年\-/.](\d{1,2})[月\-/.](\d{1,2})日?")
_MONTH_DAY_RE = re.compile(r"(\d{1,2})月(\d{1,2})日")
_ROUTE_ARROW_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})?\s*(?:开|出发)?\s*[—\-到至→,，]\s*([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})?\s*(?:到|抵达)?"
)
_DEPART_RE = re.compile(r"([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})\s*开")
_ARRIVE_RE = re.compile(r"([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})\s*到")
_SEAT_RE = re.compile(r"(\d{1,2}车\s*\d{1,3}[A-F甲乙丙丁上中下]?号?(?:[一二商务硬软卧座]+)?)")
_GATE_RE = re.compile(r"检票口[:：\s]*([A-Za-z0-9\-]+)")


@dataclass(slots=True)
class ParsedTripSms:
    train_no: str
    depart_station: str
    arrive_station: str
    depart_time: datetime
    arrive_time: datetime | None
    seat_info: str = ""
    ticket_gate: str = ""


def looks_like_12306_sms(text: str) -> bool:
    if not text:
        return False
    has_train = bool(_TRAIN_NO_RE.search(text))
    hints = ("12306", "订单", "检票口", "您已购", "车", "开", "发车")
    score = sum(1 for h in hints if h in text)
    return has_train and score >= 2


def parse_12306_sms(raw_text: str, now: datetime | None = None) -> ParsedTripSms | None:
    """Deterministic zero-LLM parser for common China Railway 12306 SMS / ticket texts."""
    text = raw_text.strip()
    train_match = _TRAIN_NO_RE.search(text)
    if not train_match:
        return None
    train_no = train_match.group(1).upper()

    ref = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
    year, month, day = ref.year, ref.month, ref.day

    full_date = _FULL_DATE_RE.search(text)
    if full_date:
        year, month, day = int(full_date.group(1)), int(full_date.group(2)), int(full_date.group(3))
    else:
        md = _MONTH_DAY_RE.search(text)
        if md:
            month, day = int(md.group(1)), int(md.group(2))
            candidate = datetime(year, month, day, tzinfo=SHANGHAI_TZ)
            if candidate.date() < ref.date() - timedelta(days=2):
                year += 1

    depart_station = ""
    arrive_station = ""
    depart_hm: str | None = None
    arrive_hm: str | None = None

    dep_m = _DEPART_RE.search(text, train_match.end()) or _DEPART_RE.search(text)
    arr_start = dep_m.end() if dep_m else train_match.end()
    arr_m = _ARRIVE_RE.search(text, arr_start) or _ARRIVE_RE.search(text)
    if dep_m:
        depart_station, depart_hm = _clean_station(dep_m.group(1)), dep_m.group(2)
    if arr_m:
        arrive_station, arrive_hm = _clean_station(arr_m.group(1)), arr_m.group(2)

    if not depart_station or not arrive_station:
        route_m = _ROUTE_ARROW_RE.search(text, train_match.end()) or _ROUTE_ARROW_RE.search(text)
        if route_m:
            depart_station = depart_station or _clean_station(route_m.group(1))
            depart_hm = depart_hm or route_m.group(2)
            arrive_station = arrive_station or _clean_station(route_m.group(3))
            arrive_hm = arrive_hm or route_m.group(4)

    if not depart_station or not arrive_station:
        return None

    dep_hour, dep_min = _parse_hm(depart_hm or "09:00")
    depart_time = datetime(year, month, day, dep_hour, dep_min, tzinfo=SHANGHAI_TZ)

    arrive_time: datetime | None = None
    if arrive_hm:
        arr_hour, arr_min = _parse_hm(arrive_hm)
        arrive_time = datetime(year, month, day, arr_hour, arr_min, tzinfo=SHANGHAI_TZ)
        if arrive_time < depart_time:
            arrive_time += timedelta(days=1)

    seat_match = _SEAT_RE.search(text)
    gate_match = _GATE_RE.search(text)

    return ParsedTripSms(
        train_no=train_no,
        depart_station=depart_station,
        arrive_station=arrive_station,
        depart_time=depart_time,
        arrive_time=arrive_time,
        seat_info=seat_match.group(1).strip() if seat_match else "",
        ticket_gate=gate_match.group(1).strip() if gate_match else "",
    )


def _clean_station(raw: str) -> str:
    cleaned = re.sub(r"^(?:次|从|由|在|开往|到|至|号|，|,|。)+", "", raw.strip())
    return cleaned.rstrip("站")


def _parse_hm(hm: str) -> tuple[int, int]:
    parts = hm.split(":")
    return int(parts[0]), int(parts[1])
