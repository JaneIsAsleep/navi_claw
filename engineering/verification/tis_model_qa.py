"""Explicit paid model acceptance; credentials remain in the original local store."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'engineering' / 'verification')]
from navi.campus import CampusService
from navi.gateway import Gateway
from navi_verification.live import LiveGateway


async def main():
    out = ROOT / 'data' / 'tis-acceptance'
    out.mkdir(parents=True, exist_ok=True)
    owner = Gateway(ROOT, ROOT / 'data')
    service = CampusService(ROOT / 'data')
    report = []
    profiles = [p for p in owner.settings.endpoint_profiles() if p.get('name') in {'校园 DeepSeek', '校园 OpenAI'}]
    if len(profiles) != 2:
        raise RuntimeError('Expected two configured campus model profiles')
    for profile in profiles:
        directory = Path(tempfile.mkdtemp(prefix='model-', dir=out))
        g = LiveGateway(ROOT, directory)
        g.owner = owner
        g.settings.update({'endpoint_name': profile['name'], 'endpoint_urls': profile['urls'], 'model': profile['model'],
                           'protocol': profile['protocol'], 'notification_policy': 'strict'})
        key = owner.settings.api_key({'endpoint_id': profile['id'], 'endpoint_urls': profile['urls']})
        if not key:
            raise RuntimeError('Configured model key is unavailable')
        g.settings.api_key = lambda config=None, key=key: key
        g.campus = service
        g.tis.client.campus = service
        context = await g.tis.metadata(True)
        current = context['current_semester']
        previous = next(term['id'] for term in context['terms'] if term['id'] < current and term['term'] == '2')
        job = g.chat(f'请读取 TIS 当前学期的课表、考试安排和已选课程，以及 {previous} 学期的成绩。每类只汇报实际返回的记录数量、同步状态和时间，附 TIS 来源，不要列出课程名或成绩值。')
        await g.run_one()
        final = g.require('jobs', job['id'])
        tools = g.db.all('SELECT name,arguments,result FROM tool_calls WHERE job_id=?', (job['id'],))
        queries = [json.loads(t['arguments']) for t in tools if t['name'] == 'query_tis']
        if final['status'] != 'succeeded' or {q['area'] for q in queries} != {'timetable', 'exams', 'courses', 'grades'}:
            raise RuntimeError('Model TIS query did not complete all four areas')
        if 'tis.sustech.edu.cn' not in final['result']:
            raise RuntimeError('Model answer did not include verified TIS sources')
        entry = {'model': profile['model'], 'protocol': profile['protocol'], 'four_area_queries': True,
                 'historical_grades': any(q.get('semester') == previous and q['area'] == 'grades' for q in queries),
                 'source_links': True, 'calls': len(g.db.all('SELECT * FROM usage WHERE job_id=?', (job['id'],)))}
        if profile['name'] == '校园 DeepSeek':
            enabled = g.chat('请启用 TIS 当前学期的变更提醒，每小时持续检查课表、考试、成绩和已选课程，变化时发站内通知。')
            await g.run_one()
            if g.require('jobs', enabled['id'])['status'] != 'succeeded' or not g.tis_monitor.status()['enabled']:
                raise RuntimeError('Model did not enable TIS monitoring after explicit instruction')
            g.tick()
            await g.run_one()
            if g.tis_monitor.status()['status'] != 'checked' or g.db.all('SELECT * FROM actions'):
                raise RuntimeError('Initial real TIS monitor baseline was not quiet')
            paused = g.chat('暂停 TIS 变更提醒。')
            await g.run_one()
            if g.require('jobs', paused['id'])['status'] != 'succeeded' or g.tis_monitor.status()['enabled']:
                raise RuntimeError('Model did not pause TIS monitoring')
            entry['explicit_enable_quiet_real_baseline_pause'] = True
        g.tis_monitor.configure(False)
        report.append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
    (out / 'model-results.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as error:
        print(json.dumps({'status': 'failed', 'type': type(error).__name__, 'reason': str(error) if type(error) is RuntimeError else 'No private model or campus response exported.'}))
        raise SystemExit(1) from None
