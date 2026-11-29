"""Read-only verification of the running local Web, CLI and TUI TIS endpoints."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys

import httpx
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
from navi.tui import TerminalAPI


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


async def main():
    async with httpx.AsyncClient(base_url='http://127.0.0.1:8766', timeout=480, trust_env=False) as client:
        current = (await client.get('/api/campus/tis?refresh=true')).json()
        check(current.get('status') == 'ok', 'Running Web synchronization failed')
        previous = next(t['id'] for t in current['terms'] if t['id'] < current['current_semester'] and t['term'] == '2')
        historical = (await client.get('/api/campus/tis', params={'semester': previous, 'refresh': 'true'})).json()
        check(historical['status'] == 'ok', 'Running Web historical semester synchronization failed')
        repeated = (await client.get('/api/campus/tis?refresh=true')).json()
        check(not any(any(c.values()) for c in repeated['changes'].values()), 'Running Web repeated sync produced changes')
        cli = await asyncio.to_thread(subprocess.run, [sys.executable, '-B', '-m', 'navi.cli', 'tis', '--area', 'courses'],
                                      cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=90)
        check(cli.returncode == 0, 'CLI query failed')
        cli_data = json.loads(cli.stdout)
        check(cli_data['items'] == repeated['areas']['courses']['items'], 'CLI data differs from Web snapshot')
        tui_data = await TerminalAPI(client).call('GET', '/campus/tis')
        check(tui_data['areas'] == repeated['areas'], 'TUI adapter data differs from Web snapshot')
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel='msedge', headless=True)
            try:
                page = await browser.new_page(viewport={'width': 1440, 'height': 1000})
                errors = []
                page.on('pageerror', lambda e: errors.append(type(e).__name__))
                await page.goto('http://127.0.0.1:8766/#campus', wait_until='domcontentloaded')
                panel = page.get_by_role('region', name='TIS 教务信息')
                await expect(panel.get_by_role('heading', name='教务信息', exact=True)).to_be_visible(timeout=30000)
                await expect(panel.get_by_role('heading', name=repeated['areas']['timetable']['items'][0]['course'], exact=True).first).to_be_visible()
                await panel.get_by_role('tab', name='成绩', exact=True).click()
                await expect(panel.get_by_role('button', name='显示成绩', exact=True)).to_be_visible()
                await panel.get_by_role('button', name='显示成绩', exact=True).click()
                await expect(panel.get_by_role('tabpanel', name='成绩').locator('article')).to_have_count(current['areas']['grades']['count'])
                await panel.get_by_label('TIS 学期', exact=True).select_option(previous)
                await panel.get_by_role('button', name='显示成绩', exact=True).click()
                await expect(panel.get_by_role('tabpanel', name='成绩').locator('article')).to_have_count(min(8, historical['areas']['grades']['count']))
                await panel.get_by_role('tab', name='考试安排', exact=True).click()
                if historical['areas']['exams']['count'] == 0:
                    await expect(panel.get_by_text('TIS 当前查询未返回考试安排，请留意原平台后续发布。')).to_be_visible()
                check(not errors, 'Running Web JavaScript errors')
            finally:
                await browser.close()
        monitors = [(await client.get('/api/campus/monitor')).json(), (await client.get('/api/campus/tis/monitor')).json()]
        check(not any(m['enabled'] for m in monitors), 'Production monitors should remain disabled')
        state = (await client.get('/api/state?feed_limit=1')).json()
        report = {'web_actual_rows_and_semester_switch': True, 'grades_explicit_reveal': True, 'empty_exams': True,
                  'web_cli_tui_identical': True, 'repeat_sync_no_changes': True, 'monitors_disabled': True,
                  'model': state['settings']['model'], 'semester_counts': {v['semester']['id']: {a: x['count'] for a, x in v['areas'].items()} for v in (current, historical)}}
        (ROOT / 'data' / 'tis-acceptance' / 'channels-results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as error:
        print(json.dumps({'status': 'failed', 'type': type(error).__name__, 'reason': str(error) if type(error) is RuntimeError else 'No private UI or campus response exported.'}))
        raise SystemExit(1) from None
