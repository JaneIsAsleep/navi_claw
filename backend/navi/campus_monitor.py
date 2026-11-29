"""Opt-in campus polling through the existing scheduler and approval/Outbox path."""
import asyncio
import hashlib
import json
from datetime import datetime

from .campus import CampusError, CampusSessionExpired
from .campus_dashboard import CAMPUS_TZ
from .model import AgentError
from .storage import packed


class CampusMonitor:
    def __init__(self, gateway):
        self.g = gateway

    def _schedule(self):
        return self.g.db.one("SELECT s.*,t.state FROM schedules s JOIN tasks t ON t.id=s.task_id "
                             "WHERE s.kind='campus' AND t.state IN ('active','paused') ORDER BY s.created DESC LIMIT 1")

    def _state(self):
        row = self.g.db.one("SELECT value FROM settings WHERE key='campus_monitor_state'")
        return json.loads(row["value"]) if row else {}

    def _save(self, state, conn=None):
        with self.g.db.transaction(conn) as write:
            write.execute("INSERT INTO settings(key,value) VALUES('campus_monitor_state',?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (packed(state),))

    def status(self):
        schedule, state = self._schedule(), self._state()
        return {"enabled": bool(schedule and schedule["enabled"] and schedule["state"] == "active"),
                "schedule_id": schedule["id"] if schedule else None,
                "interval_seconds": schedule["interval_seconds"] if schedule else 3600,
                "next_due": schedule["next_due"] if schedule and schedule["enabled"] else None,
                "last_checked": state.get("last_checked"), "last_success": state.get("last_success"),
                "status": state.get("status", "idle"), "error": state.get("error", "")}

    def configure(self, enabled, interval_seconds=3600):
        if type(enabled) is not bool or type(interval_seconds) not in (int, float) or not 300 <= interval_seconds <= 86400:
            raise ValueError("校园自动检查周期应为 300 至 86400 秒，并指定是否启用")
        schedule = self._schedule()
        if enabled:
            if not self.g.campus.status()["logged_in"]:
                raise CampusSessionExpired("请先登录校园平台，再启用自动检查")
            if schedule:
                self.g.edit_schedule(schedule["id"], {"operation": "resume", "interval_seconds": interval_seconds,
                                                      "next_due": self.g.clock()})
            else:
                schedule = self.g.schedule({"kind": "campus", "title": "校园公告与截止事项检查",
                                            "instruction": "检查 Blackboard 新公告、截止时间变化和临近截止事项，变化时提醒。",
                                            "interval_seconds": interval_seconds, "next_due": self.g.clock()})
            state = self._state()
            scope = self.g.campus.session_key()
            if state.get("scope") != scope or state.get("schedule_id") != schedule["id"]:
                state = {"scope": scope, "schedule_id": schedule["id"]}
            state.update(status="waiting", error="")
            self._save(state)
        elif schedule:
            self.g.edit_schedule(schedule["id"], {"operation": "pause"})
            self._save({**self._state(), "status": "paused", "error": ""})
        return self.status()

    def _approve(self, job):
        if json.loads(job["config"])["notification_policy"] == "daily":
            for action in self.g.db.all("SELECT * FROM actions WHERE job_id=? AND kind='notification' AND status='pending'", (job["id"],)):
                self.g.decide(action["id"], "approve", action["content_hash"], actor="policy",
                              basis="用户已启用校园自动检查；普通站内提醒策略")

    async def run(self, job):
        schedule = self._schedule()
        if not schedule or schedule["task_id"] != job["task_id"] or not schedule["enabled"] or schedule["state"] != "active":
            return {"status": "paused", "changes": 0}
        state = self._state()
        if state.get("job_id") == job["id"]:
            self._approve(job)
            return state.get("result", {"status": state.get("status"), "changes": 0})
        now, scope = self.g.clock(), self.g.campus.session_key()
        if state.get("schedule_id") != schedule["id"]:
            state = {"scope": scope, "schedule_id": schedule["id"]}
        try:
            if not scope or state.get("scope", scope) != scope:
                raise CampusSessionExpired("校园登录已失效或变化，请登录后重新启用自动检查")
            async with asyncio.timeout(100):
                dashboard = await self.g.campus.dashboard(True)
            coverage = dashboard.get("coverage", {})
            if any(coverage.get(name) == "failed" for name in ("announcements", "calendar")):
                raise CampusError("校园数据读取不完整，本次未更新比较基线")
        except (CampusError, TimeoutError) as error:
            expired = isinstance(error, CampusSessionExpired)
            message = str(error) if isinstance(error, CampusError) else "校园平台读取超时"
            with self.g.db.transaction() as conn:
                if expired:
                    conn.execute("UPDATE schedules SET enabled=0,updated=? WHERE id=?", (now, schedule["id"]))
                    conn.execute("UPDATE tasks SET state='paused',updated=? WHERE id=?", (now, schedule["task_id"]))
                    self.g.propose(job["id"], "notification", "校园自动检查已暂停", "inbox",
                                   "校园登录已失效或变化，请到校园页重新登录并启用自动检查。", conn=conn, auto_approve=False)
                self._save({**state, "last_checked": now, "status": "auth_required" if expired else "failed", "error": message}, conn)
            self._approve(job)
            raise AgentError(message, code="campus_auth_required" if expired else "campus_unavailable") from None
        # Pause/logout/cancel while the request was running wins over a late response.
        current = self._schedule()
        if not current or not current["enabled"] or current["state"] != "active" or self.g.campus.session_key() != scope:
            return {"status": "paused", "changes": 0}
        prior = state.get("snapshot")
        snapshot, alerted, lines = {}, set(state.get("alerted", [])), []
        live_alerts = set()
        for area in ("recent_messages", "deadlines"):
            for item in dashboard.get(area, []):
                key = item["id"]
                fact = {field: item.get(field) for field in ("title", "course", "content_hash", "summary", "due_at", "time_precision", "due_label")}
                digest = hashlib.sha256(packed(fact).encode()).hexdigest()
                snapshot[key] = {"digest": digest, "due_at": item.get("due_at"), "due_label": item.get("due_label")}
                previous = (prior or {}).get(key)
                label = f"{item.get('course') or 'Blackboard'} · {item['title']}"
                change = ""
                if prior is not None and previous is None:
                    change = f"新增{'截止事项' if area == 'deadlines' else '公告'}：{label}"
                elif previous and previous["digest"] != digest:
                    if area == "deadlines" and previous.get("due_at") != item.get("due_at"):
                        change = f"截止时间变化：{label}，{previous.get('due_label')} → {item.get('due_label')}"
                    else:
                        change = f"内容更新：{label}"
                if area == "deadlines":
                    due = item["due_at"]
                    if item.get("time_precision") == "date":
                        days = (datetime.fromtimestamp(due, CAMPUS_TZ).date() - datetime.fromtimestamp(now, CAMPUS_TZ).date()).days
                        bucket = "今天" if days == 0 else "明天" if days == 1 else ""
                    else:
                        remaining = due - now
                        bucket = "1 小时内" if 0 <= remaining <= 3600 else "24 小时内" if 0 <= remaining <= 86400 else ""
                    token = f"{key}:{due}:{bucket}"
                    if bucket:
                        live_alerts.add(token)
                        if token not in alerted:
                            change = (change + "；" if change else f"临近截止：{label}，") + bucket + "截止"
                    if change and item.get("due_label") and "→" not in change:
                        change += "，" + item["due_label"]
                if change:
                    lines.append(change + ("\n" + item["url"] if item.get("url") else ""))
        result = {"status": "checked", "changes": len(lines), "baseline_created": prior is None}
        next_state = {"scope": scope, "schedule_id": schedule["id"], "snapshot": snapshot,
                      "alerted": sorted(live_alerts), "last_checked": now, "last_success": now,
                      "status": "checked", "error": "", "job_id": job["id"], "result": result}
        with self.g.db.transaction() as conn:
            if lines:
                body = "\n\n".join(lines[:40])
                if len(lines) > 40:
                    body += f"\n\n另有 {len(lines) - 40} 项变化，请在校园页查看。"
                self.g.propose(job["id"], "notification", "校园信息更新", "inbox", body, conn=conn, auto_approve=False)
            self._save(next_state, conn)
        self._approve(job)
        self.g.db.event("campus.checked", result, job["id"], now)
        return result
