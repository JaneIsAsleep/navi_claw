"""Account/semester/area-isolated TIS snapshots and atomic incremental changes."""
import asyncio
import json

from .campus import CampusError, CampusSessionExpired
from .storage import packed
from .tis import AREAS, LABELS, ORIGIN, PAGES, TisClient, digest


class TisSync:
    def __init__(self, gateway):
        self.g = gateway
        self.client = TisClient(gateway.campus)
        self.lock = asyncio.Lock()
        self.generation = 0

    def active(self):
        row = self.g.db.one("SELECT value FROM settings WHERE key='tis_active'")
        state = json.loads(row["value"]) if row else {}
        scope = self.g.campus.session_key()
        return state if scope and state.get("scope") == scope else {}

    def save_active(self, state):
        self.g.db.execute("INSERT INTO settings(key,value) VALUES('tis_active',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (packed(state),))

    def disconnect(self):
        self.generation += 1
        self.g.db.execute("DELETE FROM settings WHERE key='tis_active'")

    async def metadata(self, refresh=False):
        state = self.active()
        if state and not refresh and self.g.clock() - state.get("verified_at", 0) < 60:
            return state
        scope, generation = self.g.campus.session_key(), self.generation
        try:
            async with asyncio.timeout(85):
                context = await self.client.context()
        except (CampusError, TimeoutError) as error:
            expired = isinstance(error, CampusSessionExpired)
            message = str(error) if isinstance(error, CampusError) else "TIS 学期读取超时"
            if state and scope == self.g.campus.session_key() and generation == self.generation:
                state = {**state, "status": "auth_required" if expired else "failed", "error": message}
                self.save_active(state)
                return state
            raise CampusSessionExpired(message) if expired else CampusError(message) from None
        if not scope or scope != self.g.campus.session_key() or generation != self.generation:
            raise CampusSessionExpired("校园账号已变化，请重新读取 TIS")
        state = {**context, "scope": scope, "verified_at": self.g.clock(), "status": "ready", "error": ""}
        self.save_active(state)
        return state

    @staticmethod
    def term(context, semester=None):
        selected = context["current_semester"] if semester in (None, "", "current") else semester
        for term in context["terms"]:
            if term["id"] == selected:
                return term
        raise ValueError("请选择 TIS 学期列表中的学期")

    def view(self, context, semester=None, *, include_grades=True):
        term = self.term(context, semester)
        areas = {}
        for area in AREAS:
            row = self.g.db.one("SELECT * FROM tis_snapshots WHERE account=? AND semester=? AND area=?", (context["account"], term["id"], area))
            areas[area] = {"status": row["status"] if row else "never", "error": row["error"] if row else "",
                           "checked_at": row["checked"] if row else None, "synced_at": row["succeeded"] if row else None,
                           "revision": row["revision"] if row else 0, "raw_count": row["raw_count"] if row else 0,
                           "items": json.loads(row["data"]) if row and (include_grades or area != "grades") else [],
                           "count": row["item_count"] if row else 0, "url": ORIGIN + PAGES[area],
                           "stale": bool(row and (row["status"] != "ok" or context["status"] != "ready" or self.g.clock() - (row["succeeded"] or 0) > 3600))}
        statuses = [a["status"] for a in areas.values()]
        overall = context["status"] if context["status"] != "ready" else (
            "auth_required" if "auth_required" in statuses else "ok" if all(s == "ok" for s in statuses) else
            "partial" if any(s == "ok" for s in statuses) else "idle" if all(s == "never" for s in statuses) else "failed")
        return {"source": "TIS", "semester": term, "terms": context["terms"], "current_semester": context["current_semester"],
                "status": overall, "error": context.get("error", ""), "permissions": context["permissions"], "areas": areas}

    async def dashboard(self, semester=None, refresh=False):
        if refresh:
            return await self.sync(semester)
        context = await self.metadata()
        return self.view(context, semester)

    def record(self, account, term, area, result=None, error=None):
        now = self.g.clock()
        with self.g.db.transaction() as conn:
            row = conn.execute("SELECT * FROM tis_snapshots WHERE account=? AND semester=? AND area=?", (account, term, area)).fetchone()
            prior = json.loads(row["data"]) if row else []
            revision = row["revision"] if row else 0
            if error:
                state = "auth_required" if isinstance(error, CampusSessionExpired) else "failed"
                conn.execute("INSERT INTO tis_snapshots(account,semester,area,status,error,checked) VALUES(?,?,?,?,?,?) "
                             "ON CONFLICT(account,semester,area) DO UPDATE SET status=excluded.status,error=excluded.error,checked=excluded.checked",
                             (account, term, area, state, str(error), now))
                return {"added": 0, "changed": 0, "removed": 0}
            old = {v["id"]: v for v in prior}
            current, counts = [], {"added": 0, "changed": 0, "removed": 0}
            for value in result["items"]:
                item = dict(value)
                content_hash = digest(item)
                previous = old.pop(item["id"], None)
                changed = not previous or previous["content_hash"] != content_hash
                item.update(content_hash=content_hash, fetched_at=now, updated_at=now if changed else previous["updated_at"])
                current.append(item)
                if changed:
                    kind = "changed" if previous else "added"
                    counts[kind] += 1
                    conn.execute("INSERT INTO tis_changes(account,semester,area,item_id,kind,title,created) VALUES(?,?,?,?,?,?,?)",
                                 (account, term, area, item["id"], kind, item["course"], now))
            for item in old.values():
                counts["removed"] += 1
                conn.execute("INSERT INTO tis_changes(account,semester,area,item_id,kind,title,created) VALUES(?,?,?,?,?,?,?)",
                             (account, term, area, item["id"], "removed", item["course"], now))
            conn.execute("INSERT INTO tis_snapshots(account,semester,area,data,status,error,checked,succeeded,revision,raw_count,item_count) "
                         "VALUES(?,?,?,?,'ok','',?,?,?,?,?) ON CONFLICT(account,semester,area) DO UPDATE SET "
                         "data=excluded.data,status='ok',error='',checked=excluded.checked,succeeded=excluded.succeeded,"
                         "revision=excluded.revision,raw_count=excluded.raw_count,item_count=excluded.item_count",
                         (account, term, area, packed(current), now, now, revision + (1 if any(counts.values()) or not row or not row["succeeded"] else 0), result["raw_count"], len(current)))
            return counts

    async def sync(self, semester=None, areas=None):
        selected = tuple(areas) if areas is not None else AREAS
        if not selected or any(a not in AREAS for a in selected):
            raise ValueError("无效的 TIS 数据类型")
        async with self.lock:
            scope, generation = self.g.campus.session_key(), self.generation
            context = await self.metadata(True)
            term = self.term(context, semester)
            if context["status"] != "ready":
                value = self.view(context, term["id"])
                value["changes"] = {}
                return value
            changes = {}
            for area in selected:
                result, error = None, None
                try:
                    if not context["permissions"].get(area):
                        raise CampusError("当前学生菜单未授权此数据")
                    async with asyncio.timeout(90):
                        result = await self.client.fetch(area, term)
                except (CampusError, TimeoutError) as exc:
                    error = exc if isinstance(exc, CampusError) else CampusError("TIS 读取超时，保留上次数据")
                if not scope or scope != self.g.campus.session_key() or generation != self.generation:
                    raise CampusSessionExpired("校园账号已变化，本次结果未保存")
                changes[area] = self.record(context["account"], term["id"], area, result, error)
                if isinstance(error, CampusSessionExpired):
                    context.update(status="auth_required", error=str(error))
                    self.save_active(context)
                    break
            value = self.view(context, term["id"])
            value["changes"] = changes
            self.g.db.event("tis.synced", {"semester": term["id"], "status": value["status"], "changes": changes}, now=self.g.clock())
            return value

    async def query(self, area, semester=None, refresh=False, offset=0):
        if area not in AREAS or type(offset) is not int or not 0 <= offset <= 20000:
            raise ValueError("TIS 查询类型或分页无效")
        context = await self.metadata()
        value = self.view(context, semester, include_grades=area == "grades")
        if refresh or value["areas"][area]["status"] == "never":
            value = await self.sync(semester, [area])
        data = value["areas"][area]
        items = data["items"]
        return {**{k: v for k, v in data.items() if k != "items"}, "source": "TIS " + LABELS[area],
                "semester": value["semester"], "status": value["status"] if value["status"] in {"auth_required", "failed"} else data["status"],
                "error": value.get("error") or data["error"], "items": items[offset:offset + 20], "total": len(items),
                "offset": offset, "next_offset": offset + 20 if offset + 20 < len(items) else None,
                "title": "TIS " + LABELS[area]}
