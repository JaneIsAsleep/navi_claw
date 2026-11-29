"""Synthetic browser QA. No real campus pages or credentials are used."""
import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
from navi.gateway import Gateway
from navi.tis import AREAS, normalize
from playwright.async_api import async_playwright, expect

OUT = ROOT / 'data' / 'campus-repair-qa'
OUT.mkdir(exist_ok=True)
g = Gateway(ROOT, OUT / 'synthetic-db')
state = g.snapshot(feed_limit=20)
profile_urls = {'messages': 'https://gateway.example/v1/messages', 'chat_completions': 'https://gateway.example/v1/chat/completions'}
state['settings'].update(endpoint_id='qa-deepseek', model='deepseek-v4-flash', protocol='messages', api_key_configured=True,
                         endpoint_profiles=[
                             {'id': 'qa-deepseek', 'name': '校园 DeepSeek', 'urls': profile_urls, 'model': 'deepseek-v4-flash', 'protocol': 'messages'},
                             {'id': 'qa-openai', 'name': '校园 OpenAI', 'urls': profile_urls, 'model': 'gpt-5.6-sol', 'protocol': 'chat_completions'},
                         ])
settings_updates = []
now = time.time()
messages = [{'id': f'm{i}', 'title': f'虚构课程公告 {i}', 'course': '界面验收用课程', 'published_at': now,
             'published_label': '11月29日 10:00', 'summary': '这是用于检查界面加载和刷新行为的虚构内容。', 'kind': 'notice',
             'url': 'https://bb.sustech.edu.cn/', 'attachments': []} for i in range(20)]
deadlines = [{'id': f'd{i}', 'title': f'虚构作业 {i}', 'course': '界面验收用课程', 'due_at': now + 86400*(i+1),
              'due_label': f'12月{i+1}日 时间未注明', 'time_precision': 'date', 'kind': 'assignment',
              'url': 'https://bb.sustech.edu.cn/', 'source': 'Blackboard 日历', 'summary': '核对日期后提交示例。'} for i in range(12)]
dashboard = {'logged_in': True, 'generated_at': now, 'cached_at': now, 'brief': '已读取虚构公告与截止事项。',
             'summary_status': 'unavailable', 'summary': {'courses': 1, 'messages': 20, 'deadlines': 12},
             'recent_messages': messages, 'deadlines': deadlines,
             'coverage': {'announcements_read': 20, 'calendar_events_read': 12, 'calendars_read': 1,
                          'calendar_days': 90, 'attachments_parsed': False, 'warnings': []}}
scenario = {'mode': 'normal', 'expired': False}
monitor = {'enabled': False, 'interval_seconds': 3600, 'status': 'idle', 'error': ''}
tis_monitor = {**monitor, 'semester': 'current'}
terms = [{'id': '2026-2027:1', 'year': '2026-2027', 'term': '1', 'label': '2026秋季'}, {'id': '2025-2026:2', 'year': '2025-2026', 'term': '2', 'label': '2026春季'}]
tis_raw = {
    'timetable': [{'RWH': 'TEST01', 'KEY': 'xq1_jc2', 'KSJC': 3, 'JSJC': 4, 'ZC': '', 'SKSJ': '虚构 TIS 课程\n[测试教师]\n[TEST01]\n[1-16单周][示例教室][3-4节]'}],
    'exams': [], 'grades': [{'rwid': 'test', 'glcjid': 'example', 'kcdm': 'TEST01', 'kcmc': '虚构 TIS 课程', 'xscj': 'A', 'zzcj': 'A', 'xf': 3}],
    'courses': [{'id': 'example', 'rwid': 'test', 'kcdm': 'TEST01', 'kcmc': '虚构 TIS 课程', 'sxbj': '1', 'xf': '3'}]}
tis_scenario = {'mode': 'normal'}

def tis_data(selected):
    term = terms[1] if selected == terms[1]['id'] else terms[0]
    areas = {}
    for area in AREAS:
        items = normalize(area, tis_raw[area] if term == terms[0] else [], term)
        for item in items:
            item.update(fetched_at=now, updated_at=now)
        failed = tis_scenario['mode'] == 'partial' and area == 'courses'
        areas[area] = {'items': items, 'count': len(items), 'raw_count': len(items), 'synced_at': now, 'checked_at': now,
                       'status': 'failed' if failed else 'ok', 'error': '虚构 TIS 部分读取失败' if failed else '', 'stale': failed,
                       'url': 'https://tis.sustech.edu.cn/authentication/main'}
    return {'source': 'TIS', 'terms': terms, 'semester': term, 'current_semester': terms[0]['id'], 'areas': areas,
            'permissions': dict.fromkeys(AREAS, True), 'status': tis_scenario['mode'] if tis_scenario['mode'] != 'normal' else 'ok',
            'error': '虚构 TIS 登录过期' if tis_scenario['mode'] == 'auth_required' else ''}

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

async def main():
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(ROOT / 'frontend' / 'dist')))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors = []
    try:
        async with async_playwright() as p:
            browser = await g.campus._launch_browser(p, headless=True)
            page = await browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.on('pageerror', lambda error: errors.append(error.stack))
            async def route(request):
                path = request.request.url.split('/api', 1)[1].split('?', 1)[0]
                if path == '/state':
                    value = state
                elif path == '/settings' and request.request.method == 'PUT':
                    payload = request.request.post_data_json
                    settings_updates.append(payload)
                    state['settings'].update(payload)
                    value = state['settings']
                elif path == '/feed/items':
                    value = {'items': [], 'next_cursor': None}
                elif path.endswith('/messages'):
                    value = []
                elif path == '/campus/status':
                    if scenario['mode'] == 'initial_failure':
                        return await request.fulfill(status=502, json={'detail': '虚构状态服务暂不可用'})
                    supported = scenario['mode'] != 'no_desktop'
                    value = {'logged_in': not scenario['expired'], 'browser_login_supported': supported,
                             'browser_login_error': '' if supported else '校园登录需要图形桌面。请在 Linux 桌面或启用 WSLg 的 WSL2 中启动 Navi，再完成 CAS 验证。', 'services': []}
                elif path == '/campus/dashboard':
                    if scenario['mode'] == 'refresh_failure':
                        return await request.fulfill(status=502, json={'detail': '虚构刷新连接失败'})
                    if scenario['mode'] == 'expired':
                        scenario['expired'] = True
                        return await request.fulfill(status=401, json={'detail': '虚构登录已过期'})
                    value = dashboard
                elif path == '/campus/monitor':
                    if request.request.method == 'PUT':
                        monitor.update(request.request.post_data_json)
                    value = monitor
                elif path == '/campus/tis':
                    from urllib.parse import urlsplit, parse_qs
                    value = tis_data(parse_qs(urlsplit(request.request.url).query).get('semester', ['current'])[0])
                elif path == '/campus/tis/monitor':
                    if request.request.method == 'PUT':
                        tis_monitor.update(request.request.post_data_json)
                    value = tis_monitor
                else:
                    value = []
                await request.fulfill(json=value)
            await page.route('**/api/**', route)
            url = f'http://127.0.0.1:{server.server_port}/'
            async def open_campus():
                await page.goto(url)
                try:
                    await page.get_by_role('link', name='校园', exact=True).click(timeout=5000)
                except Exception:
                    print(json.dumps({'page_errors': errors, 'body': await page.locator('body').inner_text()}, ensure_ascii=False))
                    raise
            scenario.update(mode='no_desktop', expired=True)
            await open_campus()
            await expect(page.get_by_role('button', name='使用独立浏览器登录')).to_be_disabled()
            await expect(page.get_by_text('校园登录需要图形桌面。', exact=False)).to_be_visible()
            scenario.update(mode='normal', expired=True)
            await open_campus()
            await expect(page.get_by_role('button', name='使用独立浏览器登录')).to_be_enabled()
            scenario.update(mode='normal', expired=False)
            await open_campus()
            await expect(page.get_by_text('虚构课程公告 0', exact=True)).to_be_visible()
            await expect(page.get_by_text('智能摘要暂不可用，当前显示原文摘录和已识别的日期。')).to_be_visible()
            tis_panel = page.get_by_role('region', name='TIS 教务信息')
            await expect(tis_panel.get_by_role('heading', name='虚构 TIS 课程')).to_be_visible()
            await tis_panel.get_by_label('TIS 教学周', exact=True).select_option('2')
            await expect(tis_panel.get_by_text('该教学周没有已解析的排课。')).to_be_visible()
            await tis_panel.get_by_role('tab', name='成绩', exact=True).click()
            await expect(tis_panel.get_by_text('显示成绩：A · 最终成绩：A')).to_have_count(0)
            await tis_panel.get_by_role('button', name='显示成绩', exact=True).click()
            await expect(tis_panel.get_by_text('显示成绩：A · 最终成绩：A')).to_be_visible()
            await tis_panel.get_by_role('tab', name='考试安排', exact=True).click()
            await expect(tis_panel.get_by_text('TIS 当前查询未返回考试安排，请留意原平台后续发布。')).to_be_visible()
            await tis_panel.get_by_label('TIS 学期', exact=True).select_option(terms[1]['id'])
            await expect(tis_panel.get_by_text('2026春季 · 0 项', exact=False)).to_be_visible()
            await tis_panel.get_by_label('TIS 学期', exact=True).select_option('current')
            await tis_panel.get_by_role('tab', name='已选课程', exact=True).click()
            tis_scenario['mode'] = 'partial'
            await tis_panel.get_by_role('button', name='同步 TIS', exact=True).click()
            await expect(tis_panel.get_by_role('alert')).to_contain_text('虚构 TIS 部分读取失败')
            await expect(tis_panel.get_by_role('heading', name='虚构 TIS 课程')).to_be_visible()
            tis_scenario['mode'] = 'auth_required'
            await tis_panel.get_by_role('button', name='同步 TIS', exact=True).click()
            await expect(tis_panel.get_by_text('TIS 登录已过期，下方保留上次同步内容，请在页面顶部重新登录 CAS。')).to_be_visible()
            tis_scenario['mode'] = 'normal'
            await tis_panel.get_by_role('button', name='同步 TIS', exact=True).click()
            await tis_panel.get_by_role('button', name='启用 TIS 变更提醒', exact=True).click()
            await expect(tis_panel.get_by_role('button', name='暂停 TIS 变更提醒', exact=True)).to_be_visible()
            await tis_panel.get_by_role('button', name='暂停 TIS 变更提醒', exact=True).click()
            await page.screenshot(path=str(OUT / 'desktop.png'), full_page=True)
            await page.get_by_role('button', name='显示更多公告', exact=False).click()
            await expect(page.get_by_text('虚构课程公告 17', exact=True)).to_be_attached()
            await page.get_by_role('button', name='显示更多截止事项', exact=False).click()
            await expect(page.get_by_text('虚构作业 11', exact=True)).to_be_attached()
            await page.get_by_role('button', name='启用自动检查', exact=True).click()
            await expect(page.get_by_role('button', name='暂停自动检查', exact=True)).to_be_visible()
            await page.get_by_role('button', name='暂停自动检查', exact=True).click()
            scenario['mode'] = 'refresh_failure'
            await page.get_by_role('button', name='刷新', exact=True).click()
            await expect(page.get_by_role('alert')).to_contain_text('虚构刷新连接失败')
            await expect(page.get_by_text('虚构课程公告 0', exact=True)).to_be_attached()
            scenario['mode'] = 'expired'
            await page.get_by_role('button', name='刷新', exact=True).click()
            await expect(page.get_by_role('button', name='重新登录 CAS', exact=True)).to_be_visible()
            await expect(page.get_by_text('虚构课程公告 0', exact=True)).to_be_attached()
            scenario.update(mode='initial_failure', expired=False)
            await open_campus()
            await expect(page.get_by_role('button', name='重试连接')).to_be_visible()
            scenario['mode'] = 'normal'
            await page.get_by_role('button', name='重试连接').click()
            await expect(page.get_by_text('虚构课程公告 0', exact=True)).to_be_visible()
            dashboard.update(summary_status='partial', summary_model='deepseek-v4-flash', summarized_items=24, summary_requested_items=24, model_generated=True)
            await page.get_by_role('button', name='刷新', exact=True).click()
            await expect(page.get_by_text('已为 24 个条目生成摘要，其余条目显示原文摘录。')).to_be_visible()
            await expect(page.get_by_text('摘要模型：deepseek-v4-flash。日期和来源保留校园原始记录。')).to_be_visible()
            await page.set_viewport_size({'width': 390, 'height': 844})
            await expect(page.get_by_role('heading', name='学习总览')).to_be_visible()
            overflow = await page.evaluate('document.documentElement.scrollWidth > innerWidth + 1')
            await page.screenshot(path=str(OUT / 'mobile.png'), full_page=True)
            assert not overflow, 'mobile horizontal overflow'
            await page.set_viewport_size({'width': 1440, 'height': 1000})
            await page.goto(url + '#settings')
            await expect(page.get_by_role('heading', name='模型连接', exact=True)).to_be_visible()
            await page.get_by_text('高级设置与运行记录', exact=True).click()
            await expect(page.get_by_label('模型', exact=True)).to_have_value('deepseek-v4-flash')
            await expect(page.get_by_label('API 密钥', exact=True)).to_have_value('')
            await page.get_by_label('Endpoint', exact=False).select_option('qa-openai')
            await expect(page.get_by_label('接口协议', exact=False)).to_have_value('chat_completions')
            await expect(page.get_by_label('模型', exact=True)).to_have_value('gpt-5.6-sol')
            await page.get_by_role('button', name='保存设置', exact=True).click()
            await expect(page.get_by_text('此配置的密钥已保存在本机，不回显。')).to_be_visible()
            assert settings_updates[-1]['endpoint_id'] == 'qa-openai'
            assert settings_updates[-1]['model'] == 'gpt-5.6-sol'
            assert 'api_key' not in settings_updates[-1]
            await page.get_by_label('Endpoint', exact=False).select_option('qa-deepseek')
            await expect(page.get_by_label('接口协议', exact=False)).to_have_value('messages')
            await expect(page.get_by_label('模型', exact=True)).to_have_value('deepseek-v4-flash')
            await expect(page.get_by_label('API 密钥', exact=True)).to_have_value('')
            await page.get_by_role('button', name='复制并修改地址', exact=True).click()
            await expect(page.get_by_label('连接名称', exact=False)).to_have_value('校园 DeepSeek 副本')
            await expect(page.get_by_label('Messages 完整 URL', exact=False)).to_have_value(profile_urls['messages'])
            await page.set_viewport_size({'width': 390, 'height': 844})
            settings_overflow = await page.evaluate('document.documentElement.scrollWidth > innerWidth + 1')
            assert not settings_overflow, 'settings mobile horizontal overflow'
            await page.screenshot(path=str(OUT / 'model-settings-mobile.png'), full_page=True)
            assert not errors, errors
            result = {'data': 'synthetic', 'normal': True, 'show_more': True, 'monitor_toggle': True,
                      'desktop_login_enabled_and_headless_explained': True,
                      'tis_term_switch_and_week_filter': True, 'tis_grade_explicit_reveal': True,
                      'tis_empty_exam_partial_failure_expiry_recovery': True, 'tis_monitor_separate_opt_in': True,
                      'refresh_failure_keeps_data': True, 'expired_login_keeps_data_and_offers_login': True,
                      'initial_error_and_retry': True, 'mobile_width': 390, 'horizontal_overflow': overflow,
                      'partial_summary_and_model_label': True, 'named_connection_model_protocol_restore': True,
                      'saved_connection_has_no_key_echo': True, 'copy_connection_named_separately': True,
                      'settings_mobile_horizontal_overflow': settings_overflow,
                      'page_errors': errors}
            (OUT / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(result))
            await browser.close()
    finally:
        server.shutdown()

asyncio.run(main())
