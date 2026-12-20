import json
from pathlib import Path

import pytest

from navi.context_management import (
    CHECKPOINT_FIELDS,
    COMPACT_INPUT_LIMIT,
    STATE_SECTION_LIMIT,
    chat_context,
    compaction_history,
    parse_checkpoint,
    prune_tool_results,
    summary_text,
)
from navi.gateway import Gateway
from navi.model import Reply
from navi.storage import packed, uid


ROOT = Path(__file__).resolve().parents[3]


class Clock:
    now = 1780000000.0

    def __call__(self):
        return self.now


class CheckpointModel:
    def __init__(self):
        self.calls = []
        self.checkpoint_payloads = []
        self.checkpoint = {}

    async def chat(self, **request):
        self.calls.append(request)
        if "会话检查点整理器" in request["system"]:
            self.checkpoint_payloads.append(json.loads(request["messages"][0]["content"]))
            return Reply([{"type": "text", "text": json.dumps(self.checkpoint, ensure_ascii=False)}], 321, 123)
        return Reply([{"type": "text", "text": "已收到。"}], 120, 30)


@pytest.fixture
def model():
    return CheckpointModel()


@pytest.fixture
def g(tmp_path, model):
    return Gateway(ROOT, tmp_path, model, Clock())


def test_checkpoint_parser_and_legacy_summary_fallback():
    reply = json.dumps({
        "goal": ["完成导出"],
        "facts": ["用户选择 Markdown"],
        "progress": [],
        "pending": ["等待审批"],
        "approvals": ["动作 action-1 未批准"],
        "references": ["文件 navi.md"],
    }, ensure_ascii=False)
    checkpoint = parse_checkpoint("```json\n" + reply + "\n```")
    assert checkpoint["goal"] == ["完成导出"]
    assert checkpoint["progress"] == []
    assert checkpoint["approvals"] == ["动作 action-1 未批准"]
    assert parse_checkpoint('{"facts": 3}') is None
    assert parse_checkpoint("普通文本摘要") is None

    from navi.context_management import pack_summary

    saved, narrative, structured = pack_summary(reply, {"goals": [{"id": "g1"}]})
    assert structured is True
    value = json.loads(saved)
    assert value["version"] == 2
    assert value["checkpoint"] == checkpoint
    assert value["protected"] == {"goals": [{"id": "g1"}]}
    assert "目标与约束：" in narrative and "精确引用：" in narrative
    assert summary_text(saved) == narrative

    legacy = packed({"summary": "旧版摘要正文", "protected": {"goals": []}})
    assert summary_text(legacy) == "旧版摘要正文"
    assert summary_text("纯文本摘要") == "纯文本摘要"
    plain, text, structured = pack_summary("模型没有返回结构，保留正文", {"goals": []})
    assert structured is False and text == "模型没有返回结构，保留正文"
    assert json.loads(plain)["protected"] == {"goals": []}


async def test_compaction_uses_structured_checkpoint_and_does_not_duplicate_protected_context(g, model):
    sentinel = "记忆正文-7c1-只应出现一次"
    memory = g.record("memory", {"title": "长期偏好", "body": sentinel + "甲" * 5000, "enabled": True})
    goal = g.record("goal", {"title": "完成 Navi", "state": "active", "next_step": "检查摘要"})
    session = g.session()
    reference = {"id": "ref-1", "kind": "document", "title": "参考资料", "body": "关键数字 42。" + "资料" * 1000}
    previous = g.chat("准备文档", session["id"], references=[reference])
    await g.run_one()
    action = g.propose(previous["id"], "export", "文档", "goal.md", "成果")
    model.checkpoint = {
        "goal": ["整理并导出文档"],
        "facts": ["用户已提供参考资料"],
        "progress": ["已读取参考资料"],
        "pending": ["等待用户审批导出"],
        "approvals": ["待审批动作 " + action["id"]],
        "references": ["目标 " + goal["id"], "参考资料 ref-1"],
    }
    job = g.chat("压缩当前会话", session["id"], "compact")
    await g.run_one()

    assert g.require("jobs", job["id"])["status"] == "succeeded"
    assert len(model.checkpoint_payloads) == 1
    payload = model.checkpoint_payloads[0]
    assert set(payload) == {"previous_summary", "history", "protected_references"}
    assert payload["history"][0]["references"][0]["title"] == "参考资料"
    assert payload["history"][0]["references"][0]["body"].startswith("关键数字 42。")
    assert payload["history"][0]["references"][0]["body"].endswith("[引用正文已截断]")
    assert payload["protected_references"]["goals"][0]["id"] == goal["id"]
    assert payload["protected_references"]["pending_actions"][0]["id"] == action["id"]
    assert "memories" not in payload["protected_references"]
    assert sentinel not in packed(payload)

    saved = g.require("sessions", session["id"])
    stored = json.loads(saved["summary"])
    assert stored["version"] == 2
    assert stored["checkpoint"] == model.checkpoint
    assert stored["protected"]["goals"][0]["id"] == goal["id"]
    assert stored["protected"]["pending_actions"][0]["id"] == action["id"]
    assert saved["summary_through"]
    event = next(row for row in g.audit(job["id"]) if row["kind"] == "session.compacted")
    assert event["data"]["structured"] is True
    assert event["data"]["trigger"] == "manual"
    assert event["data"]["retained_messages"] == 0
    assert event["data"]["before_chars"] > event["data"]["summary_chars"] > 0

    resumed = g.chat("继续", session["id"])
    await g.run_one()
    assert g.require("jobs", resumed["id"])["status"] == "succeeded"
    system = model.calls[-1]["system"]
    assert "目标与约束：" in system
    assert stored["summary"] in system
    assert sentinel in system
    assert system.count(sentinel) == 1
    assert '"protected"' not in system
    assert memory["id"] in system


async def test_auto_compaction_counts_summary_and_keeps_budgeted_recent_tail(g, model):
    session = g.session()
    first, second = uid(), uid()
    prior = "旧检查点：保留这段仍然有效的决定"
    with g.db.transaction() as conn:
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,job_id,created) VALUES(?,?,?,?,?,?)",
            (first, session["id"], "user", "甲" * 9000, None, g.clock.now - 10),
        )
        conn.execute(
            "INSERT INTO messages(id,session_id,role,content,job_id,created) VALUES(?,?,?,?,?,?)",
            (second, session["id"], "assistant", "乙" * 9000, None, g.clock.now - 9),
        )
        conn.execute(
            "UPDATE sessions SET summary=? WHERE id=?",
            (packed({"summary": prior, "protected": {"goals": []}}), session["id"]),
        )
    model.checkpoint = {"goal": ["继续原任务"], "facts": [prior], "progress": [], "pending": ["继续"], "approvals": [], "references": []}
    job = g.chat("继续", session["id"])
    await g.run_one()

    assert g.require("jobs", job["id"])["status"] == "succeeded"
    assert len(model.calls) == 2
    payload = model.checkpoint_payloads[0]
    assert payload["previous_summary"] == prior
    assert [row["content"] for row in payload["history"]] == ["甲" * 9000]
    saved = g.require("sessions", session["id"])
    assert saved["summary_through"] == first
    assert json.loads(saved["summary"])["version"] == 2
    assert len(model.calls[-1]["messages"]) == 2
    event = next(row for row in g.audit(job["id"]) if row["kind"] == "session.compacted")
    assert event["data"]["trigger"] == "automatic"
    assert event["data"]["retained_messages"] == 2
    assert event["data"]["message_count"] == 1


async def test_oversized_single_current_message_does_not_drop_existing_summary(g, model):
    session = g.session()
    prior = packed({"summary": "不可丢失的旧检查点", "protected": {"goals": []}})
    g.db.execute("UPDATE sessions SET summary=? WHERE id=?", (prior, session["id"]))
    job = g.chat("请求：" + "甲" * 16000, session["id"])
    await g.run_one()

    assert g.require("jobs", job["id"])["status"] == "succeeded"
    assert len(model.calls) == 1
    assert not model.checkpoint_payloads
    assert "不可丢失的旧检查点" in model.calls[0]["system"]
    assert g.require("sessions", session["id"])["summary"] == prior
    assert not [row for row in g.audit(job["id"]) if row["kind"] == "session.compacted"]


class ToolLoopModel:
    def __init__(self):
        self.calls = []

    async def chat(self, **request):
        self.calls.append(request)
        if len(self.calls) <= 2:
            return Reply([{
                "type": "tool_use",
                "id": "call-" + str(len(self.calls)),
                "name": "find_edit_targets",
                "input": {"kind": "goal", "query": ""},
            }], 100, 20)
        return Reply([{"type": "text", "text": "已整理。"}], 100, 20)


async def test_oversized_old_tool_results_are_cleared_but_kept_in_local_audit(tmp_path):
    model = ToolLoopModel()
    g = Gateway(ROOT, tmp_path, model, Clock())
    for index in range(24):
        g.record("goal", {"title": f"目标 {index:02d}", "body": "细" * 240 + f"标记{index}", "state": "active", "next_step": "继续"})
    job = g.chat("继续")
    await g.run_one()

    assert g.require("jobs", job["id"])["status"] == "succeeded"
    assert len(model.calls) == 3
    second_request = model.calls[1]["messages"]
    full = second_request[2]["content"][0]["content"]
    assert len(full) > 1200
    first_result = json.loads(full)
    assert len(first_result["candidates"]) == 24
    assert first_result["candidates"][0]["body"] == "细" * 240

    third_request = model.calls[2]["messages"]
    assert len(third_request) == 5
    assert third_request[1]["content"][0]["type"] == "tool_use"
    assert third_request[3]["content"][0]["type"] == "tool_use"
    old = third_request[2]["content"][0]
    assert old["type"] == "tool_result"
    assert old["tool_use_id"] == "call-1"
    omitted = json.loads(old["content"])
    assert omitted["omitted"]
    assert omitted["tool"] == "find_edit_targets"
    assert omitted["original_characters"] == len(full)
    assert omitted["items"][0]["id"] == first_result["candidates"][0]["id"]
    assert omitted["items"][0]["title"] == first_result["candidates"][0]["title"]
    assert len(old["content"]) < 1200
    assert "标记" not in old["content"]
    assert third_request[4]["content"][0]["content"] == full

    stored = g.db.all("SELECT name,result FROM tool_calls ORDER BY rowid")
    assert len(stored) == 2
    assert all(len(row["result"]) > 1200 and json.loads(row["result"])["candidates"] for row in stored)
    events = [row for row in g.audit(job["id"]) if row["kind"] == "context.tool_results_cleared"]
    assert len(events) == 1
    assert events[0]["data"]["cleared_tool_results"] == 1
    assert events[0]["data"]["characters_saved"] > 0
def test_tool_result_pruning_keeps_latest_round_and_small_receipts():
    messages = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "small", "name": "remember", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "small", "content": "已保存 id=1"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "large", "name": "find_edit_targets", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "large", "content": "x" * 3000}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "latest", "name": "find_edit_targets", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "latest", "content": "y" * 3000}]},
    ]
    output, stats = prune_tool_results(messages)
    assert stats["cleared_tool_results"] == 1
    assert output[1]["content"][0]["content"] == "已保存 id=1"
    placeholder = json.loads(output[3]["content"][0]["content"])
    assert placeholder["omitted"]
    assert placeholder["tool"] == "find_edit_targets"
    assert output[5]["content"][0]["content"] == "y" * 3000


def test_short_references_use_actual_lengths():
    refs = [{"body": str(index) * 10} for index in range(5)]
    projected = compaction_history([{"role": "user", "content": "资料", "references": refs}])
    assert [item["body"] for item in projected[0]["references"]] == [item["body"] for item in refs]


def test_large_chat_context_prioritizes_requested_goal_without_changing_local_records():
    goals = [{"id": f"goal-{index}", "title": f"项目{index}号", "body": "甲" * 1000} for index in range(100)]
    context = {"goals": goals, "pending_tasks": [], "memories": [], "pending_actions": [{"id": "approval"}]}
    projected = chat_context(context, "项目99号进度如何")
    assert projected["goals"][0] == goals[-1]
    assert len(packed(projected["goals"])) <= STATE_SECTION_LIMIT
    assert projected["partial_totals"] == {"goals": 100}
    assert projected["pending_actions"] == context["pending_actions"]
    assert len(context["goals"]) == 100


def test_pruning_preserves_large_writes_unknown_tools_and_errors():
    for name in ("schedule_campus_deadlines", "remember", "future_tool", "query_tis"):
        messages = [
            {"role": "assistant", "content": [{"type": "tool_use", "name": name, "id": "old"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "old",
                                          "is_error": name == "query_tis", "content": "x" * 3000}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "new", "content": "ok"}]},
        ]
        assert prune_tool_results(messages) == (messages, {})


def insert_history(g, session_id, sizes):
    for index, size in enumerate(sizes):
        g.db.execute("INSERT INTO messages(id,session_id,role,content,job_id,created) VALUES(?,?,?,?,?,?)",
                     (uid(), session_id, ("user", "assistant")[index % 2], str(index) * size,
                      None, g.clock.now - len(sizes) + index))


async def test_automatic_summary_is_private_and_budgeted(g, model, monkeypatch):
    session = g.session()
    insert_history(g, session["id"], [9000, 15800])
    g.record("memory", {"title": "偏好", "body": "MEMORY_SENTINEL", "enabled": True})
    model.checkpoint = {"goal": ["CHECKPOINT_SENTINEL" + "甲" * 500]}
    deltas = []
    chat = model.chat

    async def stream(**request):
        reply = await chat(**request)
        await request["on_delta"](reply.text)
        return reply

    async def observe(job_id, event, data):
        if event == "delta":
            deltas.append(data["text"])

    monkeypatch.setattr(model, "chat", stream)
    monkeypatch.setattr(g, "emit", observe)
    g.chat("继续", session["id"], references=[{"body": "资料"}])
    await g.run_one()
    assert deltas == ["已收到。"]
    request = model.calls[-1]
    assert request["system"].count("MEMORY_SENTINEL") == 1
    assert request["system"].count("CHECKPOINT_SENTINEL") == 1
    assert '"protected"' not in request["system"]
    assert request["messages"][-1]["content"].count("继续") == 1
    summary = summary_text(g.require("sessions", session["id"])["summary"])
    assert len(summary) + sum(len(item["content"]) for item in request["messages"]) <= 16000
    g.chat("再继续", session["id"])
    await g.run_one()
    assert len(model.checkpoint_payloads) == 1


@pytest.mark.parametrize("fail_last", [False, True])
async def test_bounded_batches_only_commit_valid_summary(g, model, monkeypatch, fail_last):
    session = g.session()
    insert_history(g, session["id"], [20000] * 4)
    g.db.execute("UPDATE sessions SET summary=? WHERE id=?", ("原有决定", session["id"]))
    before = g.require("sessions", session["id"])
    chat = model.chat

    async def summarize(**request):
        model.checkpoint = {key: [] for key in CHECKPOINT_FIELDS}
        if not fail_last or not model.calls:
            model.checkpoint["goal"] = ["继续任务"]
        return await chat(**request)

    monkeypatch.setattr(model, "chat", summarize)
    job = g.chat("压缩当前会话", session["id"], "compact")
    await g.run_one()
    assert len(model.checkpoint_payloads) == 2
    assert all(len(packed(payload)) <= COMPACT_INPUT_LIMIT for payload in model.checkpoint_payloads)
    assert "继续任务" in model.checkpoint_payloads[1]["previous_summary"]
    saved = g.require("sessions", session["id"])
    if fail_last:
        assert g.require("jobs", job["id"])["status"] == "failed"
        assert saved["summary"] == before["summary"]
        assert saved["summary_through"] == before["summary_through"]
    else:
        assert g.require("jobs", job["id"])["status"] == "succeeded"
        assert saved["summary_through"] == g.messages(session["id"])[3]["id"]
