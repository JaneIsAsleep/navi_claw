"""Student-only, read-only TIS contracts verified against the official web client.

No caller-supplied URL, student identifier, role or mutation endpoint is accepted.
Remote responses are never included in exceptions or logs.
"""
import hashlib
import html
import re
from datetime import datetime

import httpx

from .campus import CampusError, CampusSessionExpired
from .campus_dashboard import CAMPUS_TZ
from .storage import packed

ORIGIN = "https://tis.sustech.edu.cn"
AREAS = ("timetable", "exams", "grades", "courses")
LABELS = {"timetable": "课表", "exams": "考试安排", "grades": "成绩", "courses": "已选课程"}
PAGES = {"timetable": "/authentication/main", "exams": "/kscxtj/queryXskscxByXh",
         "grades": "/cjgl/grcjcx/go/1", "courses": "/Xsxk/query/1"}
ENDPOINTS = {"timetable": "/xszykb/queryxszykbzong", "exams": "/kscxtj/queryXsksByxhList",
             "grades": "/cjgl/grcjcx/grcjcx", "courses": "/Xsxk/queryYxkc"}
READ_PATHS = {*ENDPOINTS.values(), "/user/me", "/component/querydangqianxnxq",
              "/component/queryxnxqdata", "/component/queryKbjg"}


def digest(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()


def clean(value):
    if value is None:
        return ""
    return html.unescape(re.sub(r"<[^>]*>", "", str(value))).strip()


def integer(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def weeks(label, mask=""):
    """TIS ZC uses a reserved index 0 followed by one bit per teaching week."""
    if re.fullmatch(r"0[01]{16,60}", mask or ""):
        return [i for i, bit in enumerate(mask) if i and bit == "1"]
    result = set()
    # Each comma-separated range can carry its own odd/even qualifier.
    for part in re.split(r"[,，、;；]", label or ""):
        parity = 1 if "单" in part else 0 if "双" in part else None
        for match in re.finditer(r"(\d{1,2})(?:\s*[-~～至—]\s*(\d{1,2}))?", part):
            start, end = int(match[1]), int(match[2] or match[1])
            if 1 <= start <= end <= 60:
                result.update(n for n in range(start, end + 1) if parity is None or n % 2 == parity)
    return sorted(result)


def base(area, term, identity, course, code=""):
    return {"id": digest([area, term["id"], identity]), "course": clean(course), "course_code": clean(code),
            "semester": term["id"], "source": "TIS " + LABELS[area], "url": ORIGIN + PAGES[area],
            "source_endpoint": ENDPOINTS[area]}


def normalize_timetable(rows, term, periods):
    times = {integer(p.get("xj")): p for p in periods}
    grouped = {}
    for row in rows:
        text = clean(row.get("SKSJ"))
        lines = text.splitlines()
        blocks = re.findall(r"\[([^\]]*)\]", lines[-1] if lines else "")
        week_label = next((v for v in blocks if re.search(r"周|单|双", v)), "")
        location = ""
        if week_label in blocks and blocks.index(week_label) + 1 < len(blocks):
            candidate = blocks[blocks.index(week_label) + 1]
            if "节" not in candidate:
                location = candidate
        start, end = integer(row.get("KSJC")), integer(row.get("JSJC"))
        day = re.search(r"xq([1-7])_", clean(row.get("KEY")))
        rwh = clean(row.get("RWH"))
        if not lines or not rwh or not day or not start or not end or start > end:
            raise CampusError("TIS 课表字段不完整，保留上次数据")
        identity = [rwh, row.get("KEY"), start, end]
        item = base("timetable", term, identity, lines[0])
        segment = {"weeks": weeks(week_label, clean(row.get("ZC"))), "week_label": week_label,
                   "week_mask": clean(row.get("ZC")), "location": location,
                   "teachers": lines[1].strip("[]") if len(lines) > 1 else "", "raw_text": text}
        item.update(course_ref=rwh, weekday=int(day[1]), period_start=start, period_end=end,
                    starts_at=clean(times.get(start, {}).get("kssj")), ends_at=clean(times.get(end, {}).get("jssj")),
                    segments=[])
        existing = grouped.setdefault(item["id"], item)
        if segment not in existing["segments"]:
            existing["segments"].append(segment)
    for item in grouped.values():
        item["segments"].sort(key=packed)
        item["weeks"] = sorted({n for segment in item["segments"] for n in segment["weeks"]})
        item["week_label"] = "；".join(dict.fromkeys(s["week_label"] for s in item["segments"]))
        item["location"] = "；".join(dict.fromkeys(s["location"] for s in item["segments"]))
        item["teachers"] = "；".join(dict.fromkeys(s["teachers"] for s in item["segments"]))
        item["parse_warnings"] = ["部分周次或地点未能解析，请查看原始排课文本"] if any(
            not s["weeks"] or not s["location"] for s in item["segments"]) else []
    return sorted(grouped.values(), key=lambda x: (x["weekday"], x["period_start"], x["id"]))


def exam_times(row):
    date_text = clean(row.get("KSRQ2"))
    time_text = clean(row.get("KSJTSJ"))
    label = " ".join(filter(None, [date_text, time_text, clean(row.get("KSSJMS"))]))
    date = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", date_text or label)
    clocks = re.findall(r"(?<!\d)(\d{1,2})[:：](\d{2})(?!\d)", time_text)
    start, end = None, None
    midnight = None
    if date:
        try:
            midnight = datetime(*map(int, date.groups()), tzinfo=CAMPUS_TZ)
        except ValueError:
            pass
    if midnight:
        if clocks:
            try:
                start = midnight.replace(hour=int(clocks[0][0]), minute=int(clocks[0][1])).timestamp()
            except ValueError:
                pass
        if start and len(clocks) >= 2:
            try:
                end = midnight.replace(hour=int(clocks[1][0]), minute=int(clocks[1][1])).timestamp()
                if end <= start:
                    end = None
            except ValueError:
                pass
    return label, start, end, "minute" if start else "date" if midnight else "unknown"


def normalize(area, rows, term, periods=None):
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise CampusError("TIS 数据格式已变化，保留上次数据")
    if area == "timetable":
        return normalize_timetable(rows, term, periods or [])
    result = {}
    for row in rows:
        if area == "grades":
            if not row.get("kcdm") or not row.get("rwid"):
                raise CampusError("TIS 成绩标识缺失，保留上次数据")
            if row.get("xnxq") and clean(row["xnxq"]) != term["year"] + term["term"]:
                raise CampusError("TIS 返回了其他学期的成绩，未保存")
            item = base(area, term, [row.get(k) for k in ("rwid", "glcjid", "bkcxbj", "xscjlb", "sffx")], row.get("kcmc"), row.get("kcdm"))
            displayed = clean(row.get("xscj"))
            final = clean(row.get("zzcj"))
            remark = clean(row.get("cjbzmc"))
            # Preserve the portal's display and status; do not invent pass/fail or GPA.
            status = "未公布" if not (displayed or final) else "已公布"
            if remark:
                status += " · " + remark
            item.update(course_ref=clean(row.get("rwid")), grade=displayed, final_grade=final,
                        converted_grade=clean(row.get("xszscj")), final_converted_grade=clean(row.get("zzzscj")),
                        credits=clean(row.get("xf")), hours=clean(row.get("xs")), status=status, remark=remark,
                        assessment=clean(row.get("khfs")), course_type=clean(row.get("kcxz")),
                        attempt=clean(row.get("bkcx")), grade_category=clean(row.get("xscjlb")),
                        status_codes={k: clean(row.get(k)) for k in ("shzt", "sfjg", "bkcxbj", "sffx")})
        elif area == "courses":
            identity = row.get("id") or row.get("rwid")
            if not identity or not row.get("kcdm"):
                raise CampusError("TIS 已选课程标识缺失，保留上次数据")
            item = base(area, term, identity, row.get("kcmc"), row.get("kcdm"))
            code = clean(row.get("sxbj"))
            item.update(course_ref=clean(row.get("rwh")), section=clean(row.get("kxh")), credits=clean(row.get("xf")),
                        teachers=clean(row.get("dgjsmc")), schedule_text=clean(row.get("pkjgmx")),
                        location=clean(row.get("skdd")), campus=clean(row.get("xiaoqumc")),
                        status={"0": "待生效", "1": "已生效", "A": "候补", "-1": "作废", "W": "退课 W"}.get(code, "未知状态"),
                        status_code=code, course_type=clean(row.get("kcxzmc")), category=clean(row.get("kclbmc")),
                        language=clean(row.get("skyymc")), grading=clean(row.get("jfzlbmc")),
                        selected_at=clean(row.get("xksj")), source_updated_at=clean(row.get("zhxgsj")))
        else:
            if not row.get("KCDM") or not row.get("KCMC"):
                raise CampusError("TIS 考试字段不完整，保留上次数据")
            identity = row.get("ID") or [row.get(k) for k in ("KCDM", "KSSJD", "KSSJDMC", "KSRQ2", "KSJC")]
            item = base(area, term, identity, row.get("KCMC"), row.get("KCDM"))
            label, start, end, precision = exam_times(row)
            item.update(time_label=label, starts_at=start, ends_at=end, time_precision=precision,
                        week=integer(row.get("DJZ")), weekday_label=clean(row.get("XQJMC")),
                        period_start=integer(row.get("KSJC")), period_end=integer(row.get("JSJC")),
                        location=clean(row.get("CDXX") or row.get("CDMC")), building=clean(row.get("JXLMC")),
                        seat=clean(row.get("ZWH")), exam_type=clean(row.get("KSSJDMC")), remark=clean(row.get("CJBZMC")),
                        status="已安排" if start else "时间待确认")
        if item["id"] in result and result[item["id"]] != item:
            raise CampusError("TIS 返回冲突记录，保留上次数据")
        result[item["id"]] = item
    return sorted(result.values(), key=lambda x: (x["course_code"], x["id"]))


class TisClient:
    def __init__(self, campus):
        self.campus = campus

    async def request(self, client, path, values=None, *, as_json=False):
        if path not in READ_PATHS:
            raise ValueError("只允许已核实的 TIS 只读接口")
        headers = {**self.campus._cookie_header(self.campus._read_session(), ORIGIN + "/"), "RoleCode": "01"}
        try:
            response = await client.post(ORIGIN + path, headers=headers, timeout=25,
                                         **({"json": values or {}} if as_json else {"data": values or {}}))
        except httpx.HTTPError:
            raise CampusError("TIS 网络请求失败，请稍后重试") from None
        if response.status_code == 401 or response.url.host == "cas.sustech.edu.cn":
            raise CampusSessionExpired("TIS 登录已失效，请重新登录 CAS")
        if response.status_code == 403:
            raise CampusError("当前账号无权读取此 TIS 数据")
        if response.is_error:
            raise CampusError(f"TIS 接口暂不可用（HTTP {response.status_code}）")
        try:
            value = response.json()
        except ValueError:
            if "text/html" in response.headers.get("content-type", "") and any(
                    token in response.text.lower() for token in ("cas/login", "authentication/", "login")):
                raise CampusSessionExpired("TIS 登录已失效，请重新登录 CAS") from None
            raise CampusError("TIS 返回了无法解析的数据，保留上次结果") from None
        if isinstance(value, dict) and value.get("code") not in (None, 200, "200"):
            if value.get("code") in (401, "401"):
                raise CampusSessionExpired("TIS 登录已失效，请重新登录 CAS")
            raise CampusError("TIS 拒绝了本次读取，请在原平台核对权限")
        return value

    async def context(self):
        if not self.campus.session_key():
            raise CampusSessionExpired("请先登录校园 CAS")
        async with self.campus._client() as client:
            user = await self.request(client, "/user/me")
            if not isinstance(user, dict) or not user.get("id") or not user.get("yhdm"):
                raise CampusSessionExpired("TIS 登录已失效，请重新登录 CAS")
            # Only the verified undergraduate student role is supported.
            roles = user.get("roleAuth", {})
            if not isinstance(roles, dict) or "01" not in roles:
                raise CampusError("当前账号没有已验证的 TIS 本科学生权限")
            menus = {"/" + str(menu.get("url", "")).lstrip("/") for menu in roles["01"] if isinstance(menu, dict)}
            current = await self.request(client, "/component/querydangqianxnxq")
            raw_terms = await self.request(client, "/component/queryxnxqdata")
            terms = []
            if not isinstance(raw_terms, list) or not isinstance(current, dict):
                raise CampusError("TIS 学期数据格式已变化")
            for raw in raw_terms:
                xn, xq = clean(raw.get("XN")), clean(raw.get("XQ"))
                if not re.fullmatch(r"\d{4}-\d{4}", xn) or not re.fullmatch(r"[1-9]", xq):
                    continue
                terms.append({"id": xn + ":" + xq, "year": xn, "term": xq, "label": clean(raw.get("XNXQMC")) or xn + ":" + xq})
            current_id = clean(current.get("XN")) + ":" + clean(current.get("XQ"))
            if current_id not in {term["id"] for term in terms}:
                raise CampusError("TIS 当前学期不在学期列表中")
            return {"account": digest(["tis", str(user["id"])]), "terms": sorted(terms, key=lambda t: t["id"], reverse=True),
                    "current_semester": current_id, "permissions": {a: a == "timetable" or PAGES[a] in menus for a in AREAS}}

    async def paged(self, client, area, params, page_size=100):
        rows, total, seen = [], None, set()
        for page in range(1, 201):
            key = "current" if area == "grades" else "pageNum"
            value = await self.request(client, ENDPOINTS[area], {**params, key: page, "pageSize": page_size}, as_json=area == "grades")
            body = value.get("content", value) if isinstance(value, dict) else None
            if not isinstance(body, dict) or not isinstance(body.get("list"), list) or type(body.get("total")) is not int:
                raise CampusError("TIS 分页格式已变化，保留上次数据")
            batch, count = body["list"], body["total"]
            if count < 0 or (total is not None and count != total) or (body.get("pageNum") is not None and body["pageNum"] != page):
                raise CampusError("TIS 分页在读取中变化，请重新同步")
            total = count
            token = digest(batch)
            if batch and token in seen:
                raise CampusError("TIS 分页重复，未覆盖旧数据")
            seen.add(token)
            rows.extend(batch)
            if len(rows) == total:
                return rows
            if not batch or len(rows) > total:
                raise CampusError("TIS 分页不完整，保留上次数据")
        raise CampusError("TIS 数据超过单次读取上限，未覆盖旧数据")

    async def fetch(self, area, term):
        xn, xq = term["year"], term["term"]
        async with self.campus._client() as client:
            periods = None
            if area == "timetable":
                rows = await self.request(client, ENDPOINTS[area], {"xn": xn, "xq": xq})
                value = await self.request(client, "/component/queryKbjg", {"xn": xn, "xq": xq, "pylx": "1"})
                periods = value.get("content") if isinstance(value, dict) else None
                if not isinstance(periods, list):
                    raise CampusError("TIS 节次时间读取失败")
            elif area == "exams":
                rows = await self.paged(client, area, {"pxn": xn, "pxq": xq, "ppylx": "1"})
            elif area == "grades":
                rows = await self.paged(client, area, {"xn": xn, "xq": xq, "pylx": "1", "cxbj": "-1"})
            elif area == "courses":
                value = await self.request(client, ENDPOINTS[area], {"p_xn": xn, "p_xq": xq, "p_pylx": "1", "p_xkfsdm": "yixuan", "p_sfgldjr": "0"})
                scope = value.get("xsxkPage", {}) if isinstance(value, dict) else {}
                if scope.get("p_xn") != xn or str(scope.get("p_xq")) != xq:
                    raise CampusError("TIS 返回了其他学期的已选课程，未保存")
                rows = value.get("yxkcList")
            else:
                raise ValueError("无效的 TIS 数据类型")
            normalized = normalize(area, rows, term, periods)
            return {"items": normalized, "raw_count": len(rows)}
