"""Normalize Blackboard facts without relying on a model or a rendered calendar view."""
import hashlib
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

CAMPUS_TZ = ZoneInfo("Asia/Shanghai")
MONTHS = {name: index for index, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
PUBLISHED = re.compile(r"发布时间[:：]\s*(\d{4})年(\d{1,2})月(\d{1,2})日(?:[^\n]*?(上午|下午)?(\d{1,2})时(\d{1,2})分)?")
CHINESE_DATE = re.compile(r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日")
ISO_DATE = re.compile(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})")
ENGLISH_DATE = re.compile(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:,?\s*(20\d{2}))?", re.I)
TIME = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})\s*(AM|PM|a\.m\.|p\.m\.)?", re.I)
CALENDAR_EVENT = re.compile(r"([A-Za-z]+,\s+[A-Za-z]+\s+\d{1,2},\s+\d{4}),\s*(\d{1,2}:\d{2})(a|p)?(.*)", re.S)
DEADLINE_WORDS = re.compile(r"截止|deadline|due|submit|提交|before|until|no later than|之前|前完成", re.I)
EXAM_WORDS = re.compile(r"exam|midterm|final|quiz|test|考试|测验|考核|答辩", re.I)
ASSIGNMENT_WORDS = re.compile(r"assignment|homework|coursework|project|report|paper|作业|项目|报告|论文|OJ", re.I)


def _stable(value):
    return hashlib.sha256(value.encode()).hexdigest()[:20]


def _published_at(details):
    match = PUBLISHED.search(details)
    if not match:
        return None
    year, month, day, period, hour, minute = match.groups()
    hour = int(hour or 0)
    if period == "下午" and hour < 12:
        hour += 12
    if period == "上午" and hour == 12:
        hour = 0
    try:
        return datetime(int(year), int(month), int(day), hour, int(minute or 0), tzinfo=CAMPUS_TZ)
    except ValueError:
        return None


def _course(info):
    match = re.search(r"(?:发布至|Posted to)[:：]\s*(.+)", info or "", re.I)
    return " ".join(match.group(1).split()) if match else ""


def _body(details):
    return re.sub(r"^\s*(?:发布时间|Posted on)[^\n]*(?:\n|$)", "", details, count=1, flags=re.I).strip()


def _summary(details):
    return " ".join(_body(details).split())[:420].rstrip(" ,，。.;；")


def _kind(title, text):
    if EXAM_WORDS.search(title):
        return "exam"
    if ASSIGNMENT_WORDS.search(title) or ASSIGNMENT_WORDS.search(text):
        return "assignment"
    return "deadline" if DEADLINE_WORDS.search(f"{title}\n{text}") else "notice"


def _topic_key(title):
    value = re.sub(r"^\[[^\]]+\]\s*", "", title.strip().casefold())
    return " ".join(re.findall(r"[\w\u4e00-\u9fff]+", value))


def _date_candidates(text, now, default_year=None, reference=None):
    candidates = []
    for pattern in (CHINESE_DATE, ISO_DATE, ENGLISH_DATE):
        for match in pattern.finditer(text):
            if pattern is ENGLISH_DATE:
                month, day, year = match.groups()
                month = MONTHS[month[:3].lower()]
            else:
                year, month, day = match.groups()
            inferred_year = int(year or default_year or now.year)
            if not year and reference and reference.month >= 10 and int(month) <= 3:
                inferred_year += 1
            candidates.append((match.start(), match.end(), inferred_year, int(month), int(day)))
    return sorted(candidates)


def _times(text):
    result = []
    for match in TIME.finditer(text):
        hour, minute, suffix = match.groups()
        hour, minute = int(hour), int(minute)
        if suffix and suffix.lower().startswith("p") and hour < 12:
            hour += 12
        if suffix and suffix.lower().startswith("a") and hour == 12:
            hour = 0
        if 0 <= hour < 24 and 0 <= minute < 60:
            result.append((hour, minute))
    return result


def _deadline_label(value, precision="minute"):
    suffix = "时间未注明" if precision == "date" else f"{value:%H:%M}"
    return f"{value.month}月{value.day}日 {suffix}"


def _upcoming(due, precision, now):
    if precision == "date":
        return now.date() <= due.date() <= (now + timedelta(days=90)).date()
    return now <= due <= now + timedelta(days=90)


def _parse_announcements(raw_items, now):
    messages, deadlines = [], []
    seen_messages = set()
    for raw in raw_items:
        title = " ".join((raw.get("title") or "").split())
        if not title:
            continue
        details = raw.get("details") or ""
        published = _published_at(details)
        course = raw.get("course") or _course(raw.get("info"))
        source_id = str(raw.get("id") or _stable(f"{course}:{title}:{details}"))
        course_id = str(raw.get("course_id") or "")
        identity = f"announcement:{course_id}:{source_id}"
        if identity in seen_messages:
            continue
        seen_messages.add(identity)
        summary = _summary(details)
        kind = _kind(title, summary)
        item = {
            "id": identity, "source_id": source_id, "title": title[:240],
            "content_hash": _stable(details + json.dumps(raw.get("attachments", []), sort_keys=True)),
            "course": course[:160], "course_id": course_id,
            "published_at": published.timestamp() if published else None,
            "published_label": _deadline_label(published) if published else "发布时间未识别",
            "summary": summary, "kind": kind, "url": raw.get("url") or "",
            "attachments": [{"title": link.get("text", "")[:160], "url": link.get("href", "")}
                            for link in raw.get("attachments", [])
                            if link.get("text") and link.get("href", "").startswith("https://bb.sustech.edu.cn/")],
        }
        body = _body(details)
        course_year = re.search(r"\b(20\d{2})\b", course)
        year = published.year if published else int(course_year.group(1)) if course_year else now.year
        candidates = _date_candidates(body, now, year, published)
        if not candidates:
            body = title
            candidates = _date_candidates(body, now, year, published)
        per_day = {}
        for index, (start, end, year, month, day) in enumerate(candidates):
            # A time belongs to its date clause, never to a date in the following clause.
            left = candidates[index - 1][1] if index else 0
            right = candidates[index + 1][0] if index + 1 < len(candidates) else len(body)
            left = max(left, start - 100, body.rfind("。", left, start) + 1, body.rfind("\n", left, start) + 1)
            punctuation = re.search(r"[。;；\n]", body[end:right])
            if punctuation:
                right = end + punctuation.start()
            clause = body[left:min(right, end + 100)]
            if kind != "exam" and not DEADLINE_WORDS.search(clause):
                continue
            times = _times(body[end:min(right, end + 100)])
            if not times and (index == 0 or left > candidates[index - 1][1]):
                times = _times(body[left:start])
            precision = "minute" if times else "date"
            hour, minute = (min(times) if kind == "exam" else max(times)) if times else (0, 0)
            try:
                due = datetime(year, month, day, hour, minute, tzinfo=CAMPUS_TZ)
            except ValueError:
                continue
            if not _upcoming(due, precision, now):
                continue
            key = due.date().isoformat()
            if key in per_day:
                continue
            per_day[key] = {
                # Source identity stays stable when a deadline moves.
                "id": f"{identity}:due:{index}", "announcement_id": identity, "source_id": source_id,
                "title": item["title"], "course": item["course"], "course_id": course_id,
                "kind": kind if kind in {"assignment", "exam"} else "deadline",
                "due_at": due.timestamp(), "due_date": key, "time_precision": precision,
                "due_label": _deadline_label(due, precision), "url": item["url"],
                "source": "Blackboard 公告", "summary": summary,
            }
        deadlines.extend(per_day.values())
        messages.append(item)
    messages.sort(key=lambda row: row["published_at"] or 0, reverse=True)
    return messages, deadlines


def _parse_calendar(raw_events, now):
    items = {}
    for raw in raw_events:
        precision = "date" if raw.get("allDay") else "minute"
        if raw.get("startDate") or raw.get("start"):
            try:
                date_text = raw.get("start") if precision == "date" and raw.get("start") else raw.get("startDate") or raw["start"]
                due = datetime.fromisoformat(str(date_text).replace("Z", "+00:00"))
                due = due.replace(tzinfo=CAMPUS_TZ) if due.tzinfo is None else due.astimezone(CAMPUS_TZ)
            except (ValueError, TypeError):
                continue
            name = " ".join(str(raw.get("title") or "Blackboard 事项").split())
        else:
            match = CALENDAR_EVENT.search(raw.get("text") or "")
            if not match:
                continue
            date_text, time_text, suffix, name = match.groups()
            try:
                due = datetime.strptime(date_text, "%A, %B %d, %Y").replace(tzinfo=CAMPUS_TZ)
                hour, minute = map(int, time_text.split(":"))
                hour = hour + 12 if suffix == "p" and hour < 12 else 0 if suffix == "a" and hour == 12 else hour
                due = due.replace(hour=hour, minute=minute)
            except ValueError:
                continue
            name = " ".join(name.split()) or "Blackboard 事项"
        if not _upcoming(due, precision, now):
            continue
        course_id = str(raw.get("calendarId") or "")
        source_id = str(raw.get("id") or raw.get("itemSourceId") or _stable(f"{course_id}:{name}:{due.date()}"))
        identity = f"calendar:{course_id}:{source_id}"
        kind = _kind(name, str(raw.get("eventType") or ""))
        items[identity] = {
            "id": identity, "source_id": source_id, "title": name[:240],
            "course": str(raw.get("calendarName") or "")[:160], "course_id": course_id,
            "kind": kind if kind in {"assignment", "exam"} else "deadline",
            "due_at": due.timestamp(), "due_date": due.date().isoformat(), "time_precision": precision,
            "due_label": _deadline_label(due, precision), "url": raw.get("url") or "",
            "source": "Blackboard 日历", "summary": "",
        }
    return list(items.values())


def build_dashboard(raw_announcements, raw_events, now=None):
    now = (now or datetime.now(CAMPUS_TZ)).astimezone(CAMPUS_TZ)
    messages, announcement_deadlines = _parse_announcements(raw_announcements, now)
    calendar = _parse_calendar(raw_events, now)
    # Join sources only when course, title and exact deadline identify a single item.
    merged = set()
    for item in calendar:
        matches = [other for other in announcement_deadlines
                   if (other["course_id"] and other["course_id"] == item["course_id"] or
                       other["course"] and other["course"].casefold() == item["course"].casefold())
                   and _topic_key(other["title"]) == _topic_key(item["title"])
                   and other["due_at"] == item["due_at"] and other["time_precision"] == item["time_precision"]]
        if len(matches) == 1 and matches[0]["id"] not in merged:
            other = matches[0]
            item.update(summary=other["summary"], announcement_id=other["announcement_id"], announcement_url=other["url"])
            merged.add(other["id"])
    deadlines = sorted([item for item in announcement_deadlines if item["id"] not in merged] + calendar,
                       key=lambda row: (row["due_at"], row["id"]))
    recent_cutoff = (now - timedelta(days=120)).timestamp()
    courses = {row["course"] for row in messages if row["course"] and (row["published_at"] or 0) >= recent_cutoff}
    courses.update(row["course"] for row in deadlines if row["course"])
    return {"logged_in": True, "generated_at": now.timestamp(),
            "summary": {"courses": len(courses), "messages": len(messages), "deadlines": len(deadlines)},
            "recent_messages": messages, "deadlines": deadlines}
