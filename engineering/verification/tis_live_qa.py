"""Explicit live, read-only acceptance using the existing local encrypted CAS session.

Never enter credentials, export portal HTML, take real-data screenshots, or print
student fields. Snapshots and aggregate evidence stay in ignored data/.
"""
import asyncio
import copy
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
from navi.campus import CampusService, CampusError
from navi.gateway import Gateway
from navi.tis import AREAS, ENDPOINTS, ORIGIN, PAGES, normalize
from playwright.async_api import async_playwright

OUT = ROOT / 'data' / 'tis-acceptance'


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def facts(items):
    return [{k: v for k, v in item.items() if k not in {'content_hash', 'updated_at', 'fetched_at'}} for item in items]


async def page_rows(page, area, term, page_number=1):
    async with page.expect_response(lambda r: urlsplit(r.url).path == ENDPOINTS[area], timeout=30000) as pending:
        if area == 'timetable':
            await page.evaluate('t => { app.jgxn=t.year; app.jgxq=t.term; app.xszykbzong(); }', term)
        elif area == 'exams':
            await page.evaluate('t => { app.queryform.pxn=t.year; app.queryform.pxq=t.term; app.page.pageNum=1; app.page.pageSize=100; app.query(1); }', term)
        elif area == 'grades':
            await page.evaluate('p => { app.qzcjForm.xn=p.term.year; app.qzcjForm.xq=p.term.term; app.qzcj.current=p.page; app.qzcj.pageSize=20; app.queryQzcj(); }', {'term': term, 'page': page_number})
        else:
            await page.evaluate('t => { app.queryform.p_xn=t.year; app.queryform.p_xq=t.term; app.queryform.p_xkfsdm="yixuan"; app.cxqhquery("0",1); }', term)
    response = await pending.value
    check(response.status == 200, 'Official page read failed: ' + area)
    body = await response.json()
    if area == 'timetable':
        rows, total = body, len(body)
        await page.wait_for_function('() => Array.isArray(app.xszykbzongdata)', timeout=10000)
    else:
        payload = body.get('content', body)
        if not isinstance(payload, dict):
            print(json.dumps({'diagnostic_area': area, 'response_fields': list(body), 'code': body.get('code'),
                              'content_type': type(payload).__name__, 'role_header': response.request.headers.get('rolecode'),
                              'safe_filter_values': {key: value for key, value in (response.request.post_data_json or {}).items() if key in {'xn', 'xq', 'pylx', 'cxbj', 'current', 'pageSize', 'xscjlb', 'sffx'}},
                              'request_parameter_names': re.findall(r'(?:^|&)([A-Za-z_]+)=', response.request.post_data or '')}))
            raise RuntimeError('Official page response did not contain rows: ' + area)
        rows = payload.get('yxkcList', payload.get('list', []))
        total = payload.get('total', len(rows))
        await page.wait_for_function('n => Array.isArray(app.data) && app.data.length === n', arg=len(rows), timeout=10000)
    await page.wait_for_timeout(200)
    # Read only visible text in memory. No HTML or screenshots are exported.
    visible = await page.locator('body').inner_text()
    if rows and area in {'grades', 'courses'}:
        check(all((r.get('kcmc') and r['kcmc'] in visible) or (r.get('kcmc_en') and r['kcmc_en'] in visible) for r in rows), 'Official rendered course fields missing: ' + area)
    return rows, total


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    service = CampusService(ROOT / 'data')
    check(bool(service.session_key()), 'Existing campus session required')
    g = Gateway(ROOT, OUT / 'snapshots')
    # The sole session remains in its existing encrypted local store.
    g.campus = service
    g.tis.client.campus = service
    context = await g.tis.metadata(True)
    check(context['status'] == 'ready' and all(context['permissions'].values()), 'Student context verification failed')
    current = g.tis.term(context)
    older = next(t for t in context['terms'] if t['id'] < current['id'] and t['term'] == '2')
    report = {'kind': 'real-read-only', 'semesters': {}, 'checks': {}, 'limits': []}
    snapshots = {}
    for term in (current, older):
        value = await g.tis.sync(term['id'])
        check(value['status'] == 'ok', 'One or more TIS interfaces failed')
        snapshots[term['id']] = value
        report['semesters'][term['id']] = {a: {'raw': value['areas'][a]['raw_count'], 'normalized': value['areas'][a]['count']} for a in AREAS}
    repeated = await g.tis.sync(current['id'])
    check(all(not any(v.values()) for v in repeated['changes'].values()), 'Repeated sync produced false changes')
    report['checks']['repeated_sync_no_changes'] = True
    reloaded = Gateway(ROOT, OUT / 'snapshots')
    reloaded.campus = service
    reloaded.tis.client.campus = service
    persisted = await reloaded.tis.dashboard(current['id'])
    check(persisted['areas']['courses']['count'] == repeated['areas']['courses']['count'], 'Restart persistence failed')
    report['checks']['snapshot_restart'] = True
    # Fault injection is labelled separately from real upstream reads.
    original = g.tis.client.fetch
    async def fail_courses(area, term):
        if area == 'courses':
            raise CampusError('验收模拟的临时接口失败')
        return await original(area, term)
    g.tis.client.fetch = fail_courses
    partial = await g.tis.sync(current['id'])
    check(partial['status'] == 'partial' and partial['areas']['courses']['items'] == repeated['areas']['courses']['items'], 'Partial failure did not retain snapshot')
    g.tis.client.fetch = original
    recovered = await g.tis.sync(current['id'])
    check(recovered['status'] == 'ok' and not any(recovered['changes']['courses'].values()), 'Recovery failed')
    report['checks']['injected_partial_failure_then_real_recovery'] = True
    async with async_playwright() as pw:
        browser, browser_context = await service._browser_context(pw, True)
        try:
            # Business pages normally inherit the authorized student role from
            # the portal's iframe. Supply that same role when opening a page directly.
            await browser_context.add_init_script("window['data-rolecode'] = '01';")
            await browser_context.set_extra_http_headers({'RoleCode': '01'})
            async def protect(route):
                path = urlsplit(route.request.url).path
                if re.search(r'/(?:add|upd|del|save|insert|delete|update|tuike)[^/]*(?:/|$)', path, re.I):
                    await route.abort()
                else:
                    await route.continue_()
            await browser_context.route('**/*', protect)
            page = await browser_context.new_page()
            for area in AREAS:
                await page.goto(ORIGIN + PAGES[area], wait_until='domcontentloaded', timeout=45000)
                await page.wait_for_function('() => typeof app !== "undefined" && !!app.$el', timeout=30000)
                # Let the official page's initial metadata queries finish before changing filters.
                await page.wait_for_timeout(1500)
                for term in (current, older):
                    rows, total = await page_rows(page, area, term)
                    if area == 'grades':
                        for number in range(2, (total + 19) // 20 + 1):
                            batch, same_total = await page_rows(page, area, term, number)
                            check(total == same_total, 'Grade total changed during UI paging')
                            rows.extend(batch)
                    snapshot = snapshots[term['id']]['areas'][area]
                    check(len(rows) == snapshot['raw_count'], 'Official portal total differs: ' + area)
                    periods = None
                    if area == 'timetable':
                        async with service._client() as client:
                            p = await g.tis.client.request(client, '/component/queryKbjg', {'xn': term['year'], 'xq': term['term'], 'pylx': '1'})
                            periods = p['content']
                    check(normalize(area, rows, term, periods) == facts(snapshot['items']), 'Official page field comparison failed: ' + area)
                    report['checks'][area + ':' + term['id'] + ':official_page_fields'] = True
                    print(json.dumps({'official_page': area, 'semester': term['id'], 'raw_count': len(rows), 'fields_match': True}), flush=True)
                    if area == 'timetable':
                        for raw in rows:
                            match = next(item for item in snapshot['items'] if item['course_ref'] == raw['RWH'] and item['period_start'] == raw['KSJC'] and item['period_end'] == raw['JSJC'] and f"xq{item['weekday']}_" in raw['KEY'])
                            check(any(segment['raw_text'] == raw['SKSJ'] and segment['weeks'] == [i for i, bit in enumerate(raw['ZC']) if i and bit == '1'] for segment in match['segments']), 'Timetable week/time/location completeness failed')
            async with service._client() as client:
                small_pages = await g.tis.client.paged(client, 'grades', {'xn': older['year'], 'xq': older['term'], 'pylx': '1', 'cxbj': '-1'}, page_size=2)
            check(normalize('grades', small_pages, older) == facts(snapshots[older['id']]['areas']['grades']['items']), 'Small-page grade retrieval differs from official page')
            report['checks']['grade_small_page_pagination_matches_official_page'] = True
        finally:
            await browser_context.close()
            await browser.close()
    if all(v['exams']['raw'] == 0 for v in report['semesters'].values()):
        report['limits'].append('Exam APIs and official pages returned zero records in both semesters. Nonempty exam dates/statuses are covered by synthetic contracts, not live record evidence.')
    report['checks']['monitors_left_disabled'] = not g.tis_monitor.status()['enabled']
    (OUT / 'results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as error:
        import traceback
        # Playwright exceptions can embed page contents and personal field values.
        print(json.dumps({'status': 'failed', 'type': type(error).__name__, 'frames': [f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in traceback.extract_tb(error.__traceback__)], 'reason': str(error) if type(error) is RuntimeError else 'Live acceptance did not complete; no private response was exported.'}))
        raise SystemExit(1) from None
