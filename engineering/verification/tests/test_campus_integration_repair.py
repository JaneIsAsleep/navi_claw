from datetime import datetime, timedelta
import asyncio
import copy
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from navi.campus import BB_ANNOUNCEMENTS_URL, CampusError, CampusService, CampusSessionExpired
from navi.campus_dashboard import build_dashboard
from navi.campus_html import parse_announcements
from navi.campus_summary import merge_model_summaries
from navi.agent import Agent, campus_source_note
from navi.gateway import Gateway
from navi.model import AgentError
from navi.web import create_app


NOW = datetime(2026, 11, 29, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
ROOT = Path(__file__).resolve().parents[3]


def announcement(identity, course, body, title="Homework 1"):
    return {"id": identity, "title": title, "info": "发布至：" + course,
            "details": "发布时间：2026年11月28日 上午9时00分\n" + body, "attachments": []}


def test_same_named_work_in_two_courses_keeps_identity_and_correct_summary():
    result = build_dashboard([
        announcement("a", "Course A 2026", "提交代码，截止2026年12月1日 23:59。"),
        announcement("b", "Course B 2026", "提交论文，截止2026年12月1日 23:59。"),
    ], [], NOW)
    assert len(result["deadlines"]) == 2
    assert {row["course"] for row in result["deadlines"]} == {"Course A 2026", "Course B 2026"}
    assert all(("代码" if row["course"].startswith("Course A") else "论文") in row["summary"] for row in result["deadlines"])


def test_date_only_deadline_is_visible_without_inventing_a_clock_time():
    result = build_dashboard([announcement("a", "Course A 2026", "提交截止日期为2026年12月1日。")], [], NOW)
    row, = result["deadlines"]
    assert row["time_precision"] == "date"
    assert "时间未注明" in row["due_label"]
    assert "23:59" not in row["due_label"]


def test_past_deadline_today_is_not_upcoming_but_date_only_today_remains():
    result = build_dashboard([
        announcement("a", "Course A 2026", "请于2026年11月29日08:00前提交。"),
        announcement("b", "Course B 2026", "截止日期为2026年11月29日。"),
    ], [], NOW)
    assert [row["course"] for row in result["deadlines"]] == ["Course B 2026"]


def test_all_deadlines_are_available_and_counts_match():
    rows = [announcement(str(i), "Course A 2026", f"截止2026年12月{i}日 23:59。", f"作业{i}") for i in range(1, 10)]
    result = build_dashboard(rows, [], NOW)
    assert result["summary"]["deadlines"] == len(result["deadlines"]) == 9
    assert result["summary"]["messages"] == len(result["recent_messages"]) == 9


def test_structured_calendar_dates_keep_course_and_source_identity():
    event = {"id": "event-1", "calendarId": "course-a", "calendarName": "Course A 2026",
             "itemSourceId": "assignment-1", "title": "Assignment 1", "eventType": "Assignment",
             "startDate": "2026-12-01T15:59:00.000Z", "allDay": False}
    first = build_dashboard([], [event], NOW)["deadlines"][0]
    second = build_dashboard([], [{**event, "startDate": "2026-12-02T15:59:00.000Z"}], NOW)["deadlines"][0]
    assert first["id"] == second["id"]
    assert first["course_id"] == "course-a"
    assert first["due_label"] == "12月1日 23:59"
    assert second["due_label"] == "12月2日 23:59"


def test_publication_format_failure_does_not_silently_drop_a_real_notice():
    row = announcement("a", "Course A 2026", "截止2026年12月1日 23:59。")
    row["details"] = "发布时间未知\n截止2026年12月1日 23:59。"
    result = build_dashboard([row], [], NOW)
    assert len(result["recent_messages"]) == 1
    assert result["recent_messages"][0]["published_label"] == "发布时间未识别"
    assert len(result["deadlines"]) == 1


def test_full_html_list_empty_list_and_unknown_markup_are_distinct():
    html = '<ul id="announcementList">' + ''.join(
        f'<li class="clearfix" id="notice-{i}"><h3 class="item">作业 {i}</h3>'
        '<div class="details"><p>发布时间：2026年11月28日</p><p>截止2026年12月1日。</p></div>'
        '<div class="announcementInfo">发布至：Course A</div><a href="/file.pdf">附件</a></li>' for i in range(220)) + '</ul>'
    rows = parse_announcements(html, BB_ANNOUNCEMENTS_URL)
    assert len(rows) == 220
    assert rows[-1]["url"].endswith('#notice-219')
    assert rows[0]["attachments"] == [{"text": "附件", "href": "https://bb.sustech.edu.cn/file.pdf"}]
    assert parse_announcements('<ul id="announcementList"></ul>', BB_ANNOUNCEMENTS_URL) == []
    with pytest.raises(ValueError):
        parse_announcements('<h1>upstream unavailable</h1>', BB_ANNOUNCEMENTS_URL)


def service_with_transport(tmp_path, handler):
    service = CampusService(tmp_path, transport=httpx.MockTransport(handler))
    service._write_session([{"name": "test-session", "value": "synthetic", "domain": "bb.sustech.edu.cn", "path": "/"}])
    return service


@pytest.mark.asyncio
async def test_dashboard_preserves_full_announcements_and_distant_events_without_a_browser(tmp_path, monkeypatch):
    due = datetime.now(ZoneInfo('Asia/Shanghai')) + timedelta(days=75)
    html = '<ul id="announcementList">' + ''.join(
        f'<li class="clearfix" id="notice-{index}"><h3 class="item">Notice {index}</h3>'
        '<div class="announcementInfo">发布至：Course A</div><div class="details">Body</div></li>'
        for index in range(220)) + '</ul>'

    def handler(request):
        assert request.headers['user-agent'] == 'WindowAgent/1.0'
        if 'announcement?' in str(request.url):
            return httpx.Response(200, text=html)
        if request.url.path.endswith('/calendars'):
            return httpx.Response(200, json={'calendars': [{'id': 'course-a', 'label': 'Course A', 'checked': False}]})
        assert request.url.path.endswith('/events')
        assert request.url.params['calendarIds'] == 'course-a'
        return httpx.Response(200, json=[{'id': 'distant-event', 'calendarId': 'course-a',
                                       'calendarName': 'Course A', 'title': 'Assignment',
                                       'startDate': due.isoformat(), 'allDay': False}])

    async def unexpected_browser():
        raise AssertionError('Dashboard collection must not depend on a rendered browser calendar')

    service = service_with_transport(tmp_path, handler)
    service._write_storage_state({'cookies': service._read_session(), 'origins': []}, {}, user_agent='WindowAgent/1.0')
    monkeypatch.setattr(service, '_read_context', unexpected_browser)
    result = await service.dashboard(True)
    assert len(result['recent_messages']) == result['summary']['messages'] == 220
    assert result['recent_messages'][-1]['url'].endswith('#notice-219')
    assert result['deadlines'][0]['due_at'] == due.timestamp()
    assert result['deadlines'][0]['course_id'] == 'course-a'
    assert result['coverage']['calendar_events_read'] == 1
    assert result['coverage']['warnings'] == []


@pytest.mark.asyncio
async def test_native_calendar_reads_all_accessible_ids_without_rendered_events(tmp_path):
    calls = []
    def handler(request):
        calls.append(request)
        if 'announcement?' in str(request.url):
            return httpx.Response(200, text='<ul id="announcementList"></ul>')
        if request.url.path.endswith('/calendars'):
            return httpx.Response(200, json={"calendars": [{"id": "course-a", "label": "A", "checked": False}, {"id": "course-b", "label": "B", "checked": True}]})
        assert request.url.path.endswith('/events')
        assert request.url.params['calendarIds'] == 'course-a,course-b'
        assert int(request.url.params['end']) - int(request.url.params['start']) >= 90 * 86400000
        return httpx.Response(200, json=[])
    result = await service_with_transport(tmp_path, handler).dashboard(True)
    assert result['summary']['messages'] == result['summary']['deadlines'] == 0
    assert result['coverage']['announcements'] == result['coverage']['calendar'] == 'complete'
    assert result['coverage']['calendars_read'] == 2
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_expired_dashboard_clears_saved_login_but_transport_failure_does_not(tmp_path):
    service = service_with_transport(tmp_path, lambda request: httpx.Response(302, headers={"location": "https://cas.sustech.edu.cn/cas/login"}) if request.url.host != 'cas.sustech.edu.cn' else httpx.Response(200, text='<form id="fm1"></form>'))
    service._mark_logged_in()
    with pytest.raises(CampusSessionExpired):
        await service.dashboard(True)
    assert service.status()['logged_in'] is False
    service = service_with_transport(tmp_path, lambda request: httpx.Response(503))
    with pytest.raises(CampusError):
        await service.dashboard(True)
    assert service.status()['logged_in'] is True


@pytest.mark.asyncio
async def test_partial_source_is_usable_and_coverage_exposes_failure(tmp_path):
    def handler(request):
        return httpx.Response(200, text='<ul id="announcementList"></ul>') if 'announcement?' in str(request.url) else httpx.Response(503)
    result = await service_with_transport(tmp_path, handler).dashboard(True)
    assert result['coverage']['calendar'] == 'failed'
    assert result['coverage']['warnings']
    assert result['summary']['messages'] == 0


class NoModel:
    async def chat(self, **kwargs):
        raise AgentError('synthetic model failure', code='model_timeout')


def dashboard_fixture():
    return build_dashboard([announcement('a', 'Course A 2026', '提交截止2026年12月1日23:59。')], [], NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['missing_key', 'failed', 'empty'])
async def test_basic_facts_work_without_a_summary(tmp_path, monkeypatch, mode):
    g = Gateway(ROOT, tmp_path, NoModel() if mode != 'missing_key' else None, lambda: NOW.timestamp())
    monkeypatch.setattr(g.settings, 'api_key', lambda config: '')
    async def read(refresh=False):
        return build_dashboard([], [], NOW) if mode == 'empty' else dashboard_fixture()
    monkeypatch.setattr(g.campus, 'dashboard', read)
    value = await g.campus_dashboard(True)
    assert value['summary_status'] == {'missing_key': 'unavailable', 'failed': 'failed', 'empty': 'empty'}[mode]
    assert value['model_generated'] is False
    assert value['summary']['messages'] == (0 if mode == 'empty' else 1)
    if mode == 'empty':
        assert not g.db.all('SELECT * FROM usage')


@pytest.mark.asyncio
async def test_refresh_coalesces_requests_and_restart_cache_is_scoped(tmp_path, monkeypatch):
    g = Gateway(ROOT, tmp_path, NoModel(), lambda: NOW.timestamp())
    scope = ['session-a']
    monkeypatch.setattr(g.campus, 'session_key', lambda: scope[0])
    calls = []
    async def read(refresh=False):
        calls.append(True)
        await asyncio.sleep(.01)
        return dashboard_fixture()
    monkeypatch.setattr(g.campus, 'dashboard', read)
    a, b = await asyncio.gather(g.campus_dashboard(True), g.campus_dashboard(True))
    assert a == b and len(calls) == 1
    other = Gateway(ROOT, tmp_path, NoModel(), g.clock)
    monkeypatch.setattr(other.campus, 'session_key', lambda: scope[0])
    async def failed(refresh=False):
        raise CampusError('synthetic connection failure')
    monkeypatch.setattr(other.campus, 'dashboard', failed)
    assert (await other.campus_dashboard())['cached'] is True
    fallback = await other.campus_dashboard(True)
    assert fallback['stale'] and fallback['refresh_error']
    scope[0] = 'session-b'
    with pytest.raises(CampusError):
        await other.campus_dashboard()
    assert other.campus_dashboard_cache is None


@pytest.mark.asyncio
async def test_cached_deadlines_age_out_at_their_actual_time(tmp_path, monkeypatch):
    g = Gateway(ROOT, tmp_path, NoModel(), lambda: NOW.timestamp())
    dashboard = build_dashboard([announcement('a', 'A', '截止2026年11月29日 10:01。'),
                                 announcement('b', 'B', '截止2026年11月29日。')], [], NOW)
    async def read(refresh=False):
        return dashboard
    monkeypatch.setattr(g.campus, 'dashboard', read)
    await g.campus_dashboard(True)
    g.clock = lambda: NOW.timestamp() + 120
    value = await g.campus_dashboard()
    assert value['summary']['deadlines'] == 1
    assert value['deadlines'][0]['time_precision'] == 'date'


def test_model_summary_uses_ids_even_for_same_title_and_course():
    raw = build_dashboard([announcement('a', 'A', '提交代码。'), announcement('b', 'A', '提交论文。')], [], NOW)
    first, second = raw['recent_messages']
    result = merge_model_summaries(raw, [{'brief': 'summary', 'items': {first['id']: '代码摘要'}}])
    assert result['recent_messages'][0]['summary'] == '代码摘要'
    assert result['recent_messages'][1]['summary'] == second['summary']


def monitor_gateway(tmp_path, monkeypatch, policy='daily'):
    g = Gateway(ROOT, tmp_path, NoModel(), lambda: NOW.timestamp())
    g.settings.update({'notification_policy': policy})
    monkeypatch.setattr(g.campus, 'session_key', lambda: 'synthetic-scope')
    monkeypatch.setattr(g.campus, 'status', lambda: {'logged_in': True})
    data = [dashboard_fixture()]
    async def read(refresh=False):
        return copy.deepcopy(data[0])
    monkeypatch.setattr(g.campus, 'dashboard', read)
    g.campus_monitor.configure(True, 300)
    return g, data


async def monitor_run(g):
    g.tick()
    await g.run_one()
    jobs = g.db.all("SELECT * FROM jobs WHERE kind='campus' ORDER BY created,rowid")
    return jobs[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize('policy', ['daily', 'strict'])
async def test_monitor_tracks_changes_quiet_repeats_and_existing_approval_policy(tmp_path, monkeypatch, policy):
    g, data = monitor_gateway(tmp_path, monkeypatch, policy)
    first = await monitor_run(g)
    assert first['status'] == 'succeeded'
    assert not g.db.all('SELECT * FROM actions')
    now = NOW.timestamp() + 300
    g.clock = lambda: now
    data[0]['deadlines'][0].update(due_at=NOW.timestamp() + 7200, due_label='11月29日 12:00')
    second = await monitor_run(g)
    assert second['status'] == 'succeeded', second['error']
    action, = g.db.all('SELECT * FROM actions')
    assert '截止时间变化' in action['body']
    assert action['status'] == ('approved' if policy == 'daily' else 'pending')
    assert len(g.db.all('SELECT * FROM outbox')) == (1 if policy == 'daily' else 0)
    g.deliver()
    now += 300
    await monitor_run(g)
    assert len(g.db.all('SELECT * FROM actions')) == 1
    assert not g.db.all('SELECT * FROM usage')
    # Same job replay after a process interruption is idempotent.
    await g.campus_monitor.run(second)
    assert len(g.db.all('SELECT * FROM actions')) == 1


@pytest.mark.asyncio
async def test_monitor_expires_and_pauses_with_one_notice(tmp_path, monkeypatch):
    g, _ = monitor_gateway(tmp_path, monkeypatch)
    async def expired(refresh=False):
        raise CampusSessionExpired('synthetic session expired')
    monkeypatch.setattr(g.campus, 'dashboard', expired)
    job = await monitor_run(g)
    assert job['status'] == 'failed'
    assert job['error_code'] == 'campus_auth_required'
    assert not g.campus_monitor.status()['enabled']
    assert len(g.db.all('SELECT * FROM actions')) == 1
    g.clock = lambda: NOW.timestamp() + 3600
    g.tick()
    assert len(g.db.all("SELECT * FROM jobs WHERE kind='campus'")) == 1


@pytest.mark.asyncio
async def test_partial_monitor_read_preserves_baseline(tmp_path, monkeypatch):
    g, data = monitor_gateway(tmp_path, monkeypatch)
    await monitor_run(g)
    old = g.campus_monitor._state()['snapshot']
    data[0]['coverage'] = {'calendar': 'failed'}
    g.clock = lambda: NOW.timestamp() + 300
    job = await monitor_run(g)
    assert job['status'] == 'failed'
    assert g.campus_monitor._state()['snapshot'] == old
    assert g.campus_monitor.status()['enabled']


@pytest.mark.asyncio
async def test_http_routes_distinguish_upstream_failure_from_expiration(tmp_path, monkeypatch):
    g = Gateway(ROOT, tmp_path, NoModel(), lambda: NOW.timestamp())
    failure = [CampusError('upstream unavailable')]
    async def read(refresh=False):
        raise failure[0]
    monkeypatch.setattr(g, 'campus_dashboard', read)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(g)), base_url='http://localhost') as client:
        assert (await client.get('/api/campus/dashboard')).status_code == 502
        failure[0] = CampusSessionExpired('expired')
        assert (await client.get('/api/campus/dashboard')).status_code == 401
        assert (await client.put('/api/campus/monitor', json={'enabled': True, 'interval_seconds': 1})).status_code == 400


@pytest.mark.asyncio
async def test_monitor_survives_restart_without_repeating_near_due_alert(tmp_path, monkeypatch):
    g, data = monitor_gateway(tmp_path, monkeypatch)
    data[0]['deadlines'][0].update(due_at=NOW.timestamp() + 1800, due_label='11月29日 10:30')
    await monitor_run(g)
    assert len(g.db.all('SELECT * FROM actions')) == 1
    restored = Gateway(ROOT, tmp_path, NoModel(), lambda: NOW.timestamp() + 300)
    monkeypatch.setattr(restored.campus, 'session_key', lambda: 'synthetic-scope')
    async def read(refresh=False):
        return copy.deepcopy(data[0])
    monkeypatch.setattr(restored.campus, 'dashboard', read)
    await monitor_run(restored)
    assert len(restored.db.all('SELECT * FROM actions')) == 1
    assert restored.campus_monitor.status()['last_success'] == restored.clock()


@pytest.mark.asyncio
async def test_chat_campus_tools_page_data_and_configure_monitor(tmp_path, monkeypatch):
    g, _ = monitor_gateway(tmp_path, monkeypatch)
    rows = [announcement(str(i), 'Course', '欢迎阅读。', title=f'公告{i}') for i in range(45)]
    async def read(refresh=False):
        return build_dashboard(rows, [], NOW)
    monkeypatch.setattr(g.campus, 'dashboard', read)
    job = g.chat('查看全部校园公告，暂停校园自动检查。')
    agent, config = Agent(g), g.job_config()
    result = await agent.call_tool(job, config, 'get_campus_dashboard', {})
    assert result['recent_messages_total'] == 45
    assert len(result['recent_messages']) == 20
    assert result['recent_messages_next_offset'] == 20
    second = await agent.call_tool(job, config, 'get_campus_dashboard', {'message_offset': 20})
    assert second['recent_messages'][0]['id'] != result['recent_messages'][0]['id']
    paused = await agent.call_tool(job, config, 'configure_campus_monitor', {'operation': 'pause'})
    assert not paused['enabled']


def test_campus_source_note_links_only_actual_campus_sources_and_exposes_scope():
    note = campus_source_note([{
        'coverage': {'warnings': ['公告读取失败']},
        'deadlines': [{'title': '作业', 'source': 'Blackboard 日历', 'url': 'https://bb.sustech.edu.cn/calendar'},
                      {'title': '另一作业', 'source': 'Blackboard 日历', 'url': 'https://bb.sustech.edu.cn/calendar'},
                      {'title': '恶意链接', 'url': 'javascript:alert(1)'}],
        'recent_messages': [{'title': '公告[文字]', 'url': 'https://bb.sustech.edu.cn/notice#real-id'}],
    }])
    assert note.count('https://bb.sustech.edu.cn/calendar') == 1
    assert 'https://bb.sustech.edu.cn/notice#real-id' in note
    assert 'javascript:' not in note
    assert '公告读取失败' in note and '附件正文' in note
