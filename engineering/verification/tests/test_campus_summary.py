import json
from pathlib import Path

import pytest

from navi.gateway import CAMPUS_DASHBOARD_CACHE_SECONDS, Gateway
from navi.model import Reply


ROOT = Path(__file__).resolve().parents[3]


class DashboardModel:
    def __init__(self):
        self.calls = 0

    async def chat(self, **request):
        self.calls += 1
        payload = json.loads(request["messages"][-1]["content"])
        items = {item["id"]: f"模型摘要：{item['title']}" for item in payload["items"]}
        return Reply([{"type": "text", "text": json.dumps({
            "brief": "模型生成的学习总览",
            "items": items,
        }, ensure_ascii=False)}], 100, 40)


@pytest.mark.asyncio
async def test_campus_dashboard_uses_model_summary_and_cache(tmp_path, monkeypatch):
    model = DashboardModel()
    gateway = Gateway(ROOT, tmp_path, model, lambda: 1780000000.0)
    dashboard = {
        "logged_in": True,
        "generated_at": 1780000000.0,
        "summary": {"courses": 1, "messages": 1, "deadlines": 1},
        "recent_messages": [{
            "id": "_1", "title": "Project 5", "course": "Compilers", "published_at": 1779990000.0,
            "published_label": "11月22日 23:47", "summary": "原始摘要", "kind": "assignment",
            "url": "https://bb.sustech.edu.cn/example", "attachments": [],
        }],
        "deadlines": [{
            "id": "_1:due", "title": "Project 5", "course": "Compilers", "kind": "assignment",
            "due_at": 1780100000.0, "due_label": "12月13日 23:59",
            "url": "https://bb.sustech.edu.cn/example", "source": "Blackboard 公告", "summary": "原始摘要",
        }],
    }

    async def raw_dashboard(refresh=False):
        return dashboard

    monkeypatch.setattr(gateway.campus, "dashboard", raw_dashboard)
    first = await gateway.campus_dashboard(True)
    assert first["brief"] == "模型生成的学习总览"
    assert first["recent_messages"][0]["summary"] == "模型摘要：Project 5"
    assert first["model_generated"] is True
    second = await gateway.campus_dashboard(False)
    assert second["cached"] is True
    assert model.calls == 1


@pytest.mark.asyncio
async def test_stale_campus_dashboard_returns_cache_and_schedules_refresh(tmp_path, monkeypatch):
    clock = lambda: 1780000000.0
    gateway = Gateway(ROOT, tmp_path, DashboardModel(), clock)
    gateway.campus_dashboard_cache = {
        "created": clock() - CAMPUS_DASHBOARD_CACHE_SECONDS - 1,
        "value": {
            "brief": "旧总览",
            "summary": {"courses": 1, "messages": 0, "deadlines": 0},
            "recent_messages": [],
            "deadlines": [],
        },
    }
    monkeypatch.setattr(gateway, "_schedule_campus_dashboard_refresh", lambda: True)
    result = await gateway.campus_dashboard(False)
    assert result["cached"] is True
    assert result["stale"] is True
    assert result["refresh_scheduled"] is True
    assert result["brief"] == "旧总览"


@pytest.mark.asyncio
async def test_priority_summary_preserves_brief_and_facts_without_hiding_other_messages(tmp_path, monkeypatch):
    model = DashboardModel()
    gateway = Gateway(ROOT, tmp_path, model)
    rows = [{"id": f"notice-{index}", "title": f"课程公告{index}", "course": "课程", "summary": "原文事实",
             "published_at": 1780000000.0, "url": "https://bb.sustech.edu.cn/example", "kind": "notice"} for index in range(40)]
    raw = {"summary": {"messages": 40, "deadlines": 0, "courses": 1}, "recent_messages": rows, "deadlines": []}
    async def read(refresh=False):
        return raw
    monkeypatch.setattr(gateway.campus, 'dashboard', read)
    result = await gateway.campus_dashboard(True)
    assert result['summary_status'] == 'partial'
    assert result['summarized_items'] == result['summary_requested_items'] == 24
    assert len(result['recent_messages']) == result['summary']['messages'] == 40
    assert result['brief'] == '模型生成的学习总览'
    assert result['recent_messages'][-1]['summary'] == '原文事实'
    assert result['recent_messages'][0]['raw_summary'] == '原文事实'
    assert result['recent_messages'][0]['url'] == rows[0]['url']
    assert model.calls == 3


@pytest.mark.asyncio
async def test_campus_cache_is_invalidated_when_model_key_or_connection_changes(tmp_path, monkeypatch):
    model = DashboardModel()
    gateway = Gateway(ROOT, tmp_path, model)
    async def read(refresh=False):
        return {"summary": {"messages": 1, "deadlines": 0, "courses": 1},
                "recent_messages": [{"id": "notice", "title": "公告", "summary": "事实"}], "deadlines": []}
    monkeypatch.setattr(gateway.campus, 'dashboard', read)
    gateway.settings.update({'api_key': 'synthetic-key-a'})
    await gateway.campus_dashboard()
    assert (await gateway.campus_dashboard())['cached'] is True
    gateway.settings.update({'api_key': 'synthetic-key-b'})
    assert (await gateway.campus_dashboard())['cached'] is False
    gateway.settings.update({'model': 'another-test-model'})
    result = await gateway.campus_dashboard()
    assert result['cached'] is False and result['summary_model'] == 'another-test-model'
    assert model.calls == 3
