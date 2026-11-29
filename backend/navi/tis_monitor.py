"""Explicitly enabled TIS change notifications through the existing approval path."""
import json

from .campus import CampusError, CampusSessionExpired
from .campus_monitor import CampusMonitor
from .model import AgentError
from .storage import packed, uid
from .tis import AREAS, LABELS, ORIGIN, PAGES


class TisMonitor(CampusMonitor):
    def _schedule(self):
        return self.g.db.one("SELECT s.*,t.state FROM schedules s JOIN tasks t ON t.id=s.task_id "
                             "WHERE s.kind='tis' AND t.state IN ('active','paused') ORDER BY s.created DESC LIMIT 1")

    def _state(self):
        row = self.g.db.one("SELECT value FROM settings WHERE key='tis_monitor_state'")
        return json.loads(row["value"]) if row else {}

    def _save(self, state, conn=None):
        with self.g.db.transaction(conn) as write:
            write.execute("INSERT INTO settings(key,value) VALUES('tis_monitor_state',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (packed(state),))

    def status(self):
        return {**super().status(), "semester": self._state().get("semester", "current")}

    def configure(self, enabled, interval_seconds=3600, semester="current"):
        if type(enabled) is not bool or type(interval_seconds) not in (int, float) or not 300 <= interval_seconds <= 86400:
            raise ValueError("TIS 检查周期应为 300 至 86400 秒")
        context = self.g.tis.active()
        if enabled:
            if not context or context["status"] != "ready":
                raise CampusSessionExpired("请先成功读取 TIS，再启用变更提醒")
            self.g.tis.term(context, semester)
        schedule = self._schedule()
        if enabled:
            if schedule:
                self.g.edit_schedule(schedule["id"], {"operation": "resume", "interval_seconds": interval_seconds, "next_due": self.g.clock()})
            else:
                schedule = self.g.schedule({"kind": "tis", "title": "TIS 教学信息变更检查",
                                            "instruction": "只读检查课表、考试、成绩发布状态与已选课程的变化，发送站内提醒。",
                                            "interval_seconds": interval_seconds, "next_due": self.g.clock()})
            self._save({"scope": context["scope"], "account": context["account"], "schedule_id": schedule["id"],
                        "semester": semester or "current", "cursors": {}, "status": "waiting", "error": "", "generation": uid()})
        elif schedule:
            self.g.edit_schedule(schedule["id"], {"operation": "pause"})
            self._save({**self._state(), "status": "paused", "error": "", "generation": uid()})
        return self.status()

    async def run(self, job):
        schedule, state = self._schedule(), self._state()
        if not schedule or schedule["task_id"] != job["task_id"] or not schedule["enabled"] or schedule["state"] != "active":
            return {"status": "paused", "changes": 0}
        if state.get("job_id") == job["id"]:
            self._approve(job)
            return state["result"]
        now = self.g.clock()
        try:
            if state.get("scope") != self.g.campus.session_key() or state.get("schedule_id") != schedule["id"]:
                raise CampusSessionExpired("校园账号或登录状态已变化")
            result = await self.g.tis.sync(state.get("semester", "current"))
            if result["status"] == "auth_required":
                raise CampusSessionExpired("TIS 登录已失效")
            if self.g.tis.active().get("account") != state.get("account"):
                raise CampusSessionExpired("校园账号已变化")
        except CampusError as error:
            expired = isinstance(error, CampusSessionExpired)
            current = self._schedule()
            if not current or not current["enabled"] or self._state().get("generation") != state.get("generation"):
                return {"status": "paused", "changes": 0}
            with self.g.db.transaction() as conn:
                if expired:
                    conn.execute("UPDATE schedules SET enabled=0,updated=? WHERE id=?", (now, schedule["id"]))
                    conn.execute("UPDATE tasks SET state='paused',updated=? WHERE id=?", (now, schedule["task_id"]))
                    self.g.propose(job["id"], "notification", "TIS 变更提醒已暂停", "inbox", "请重新登录校园 CAS，在校园页成功读取 TIS 后再启用变更提醒。", conn=conn, auto_approve=False)
                failure = {"status": "auth_required" if expired else "failed", "changes": 0}
                self._save({**state, **failure, "error": str(error), "last_checked": now, "job_id": job["id"], "result": failure}, conn)
            self._approve(job)
            raise AgentError(str(error), code="campus_auth_required" if expired else "campus_unavailable") from None
        current = self._schedule()
        if (not current or not current["enabled"] or current["state"] != "active" or
                self._state().get("generation") != state.get("generation") or state.get("scope") != self.g.campus.session_key()):
            return {"status": "paused", "changes": 0}
        term = result["semester"]["id"]
        cursors, lines, change_count = dict(state.get("cursors", {})), [], 0
        with self.g.db.transaction() as conn:
            for area in AREAS:
                if result["areas"][area]["status"] != "ok":
                    continue
                key = term + ":" + area
                max_id = conn.execute("SELECT COALESCE(MAX(id),0) FROM tis_changes WHERE account=? AND semester=? AND area=?", (state["account"], term, area)).fetchone()[0]
                if key in cursors:
                    rows = conn.execute("SELECT kind,COUNT(*) n FROM tis_changes WHERE account=? AND semester=? AND area=? AND id>? AND id<=? GROUP BY kind",
                                        (state["account"], term, area, cursors[key], max_id)).fetchall()
                    if rows:
                        counts = {r["kind"]: r["n"] for r in rows}
                        change_count += sum(counts.values())
                        # Grade values and course names stay out of background notifications.
                        lines.append(LABELS[area] + "：" + "，".join(f"{label} {counts[kind]} 项" for kind, label in
                                     (("added", "新增"), ("changed", "变更"), ("removed", "移除")) if counts.get(kind)) + "\n" + ORIGIN + PAGES[area])
                cursors[key] = max_id
            outcome = {"status": "checked" if result["status"] == "ok" else "partial", "changes": change_count,
                       "baseline_created": not bool(state.get("cursors"))}
            if lines:
                self.g.propose(job["id"], "notification", "TIS 教学信息有更新", "inbox", result["semester"]["label"] + "\n\n" + "\n\n".join(lines), conn=conn, auto_approve=False)
            self._save({**state, "cursors": cursors, "last_checked": now,
                        "last_success": now if result["status"] == "ok" else state.get("last_success"),
                        "status": outcome["status"], "error": "部分数据读取失败，保留原基线并在下次重试" if result["status"] != "ok" else "",
                        "job_id": job["id"], "result": outcome}, conn)
        self._approve(job)
        return outcome
