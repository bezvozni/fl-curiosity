import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, quote
from bs4 import BeautifulSoup
from ..shots import shot_session, parallel_shots, available_profiles, shot_pool
from ..profiles import MAX_WORKERS, worker_ids
from ..save_projects import save_projects
from ..save_project import save_project
from ..save_freelancer import save_freelancer
from ..save_employer import save_employer
from ..save_files import save_showcase
from ..save_project import profile_url
from ..shot_freelancer import freelancer_url
from ..diagnostics import safe_url


DATABASE = Path(__file__).resolve().parents[1] / 'state/freelancehunt.sqlite'
OUTPUT = Path(__file__).resolve().parents[1] / 'state' / 'category-links.json'
GROUP_ID = 8


def main(*, database=DATABASE, profile_id=0, output=OUTPUT, known=False, retry_errors=False):
    if known:
        return collect_known_projects(database=database, profile_id=profile_id, output=output, retry_errors=retry_errors)
    categories = group_categories(database, GROUP_ID)
    if not categories:
        raise ValueError(f'No categories in group {GROUP_ID}')
    output = Path(output)
    result = {'group_id': GROUP_ID, 'category_ids': categories, 'started_at': now(),
              'projects': [], 'complete': False}
    checkpoint(output, result)
    print(f'Group {GROUP_ID}, categories: {categories}', flush=True)
    with shot_session(profile_id=profile_id) as collect:
        result['projects'] = collect(categories)
    checkpoint(output, result)  # Сохраняем полученное и при последующей ошибке записи в БД.
    result['saved_projects'] = save_projects(result['projects'], database)
    result.update(complete=True, finished_at=now())
    checkpoint(output, result)
    return result




def collect_group_projects(*, database=DATABASE, workers=10, resume=False):
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError('Expected 1 to 256 workers')
    folder = Path(__file__).resolve().parents[1] / 'state/group8-projects-run'
    folder.mkdir(parents=True,exist_ok=True)
    ready, unavailable = available_profiles(range(workers))
    if not ready:
        raise RuntimeError('No available profiles')
    print(f'Profiles ready: {ready}; unavailable: {unavailable}',flush=True)
    if resume:
        state = json.loads((folder/'state.json').read_text(encoding='utf-8'))
        state.setdefault('previous_errors',[]).extend(state['errors'])
        state.update(errors=[],active_profiles=ready,unavailable_profiles=unavailable,workers=workers,complete=False)
    else:
        listing = main(database=database, profile_id=0, output=folder/'listing.json')
        state = {'started_at':now(),'group_id':GROUP_ID,'workers':workers,'queue':listing['projects'],
                 'active_profiles':ready,'unavailable_profiles':unavailable,
                 'saved':[],'errors':[],'complete':False}
    saved_urls = {item['url'] for item in state['saved']}
    pending = [item for item in state['queue'] if item['url'] not in saved_urls]
    checkpoint(folder/'state.json',state)
    stream = parallel_shots(pending,profile_ids=tuple(ready))
    try:
        for event in stream:
            if 'data' in event:
                data = event.pop('data')
                checkpoint(folder/f"project-{data['project_id']}.json",data)
                try:
                    counts = save_project([data],database)
                    state['saved'].append({**event,'project_id':data['project_id'],'counts':counts,
                        'attachments_complete':data.get('attachment',{}).get('complete')})
                    print(f"Saved {len(state['saved'])}/{len(state['queue'])}: project {data['project_id']}, profile {event['profile_id']}",flush=True)
                except Exception as error:
                    state['errors'].append({**event,'stage':'save','error':type(error).__name__,'message':str(error)[:500]})
            else:
                state['errors'].append(event)
            state['updated_at'] = now()
            checkpoint(folder/'state.json',state)
    finally:
        stream.close()
    state.update(finished_at=now(), complete=not state['errors'] and len(state['saved'])==len(state['queue']), all_profiles_ready=not unavailable)
    checkpoint(folder/'state.json',state)
    return state


def collect_known_projects(*, database, profile_id, output, retry_errors=False):
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        queue = [row[0] for row in db.execute("""
            SELECT p.url FROM projects p JOIN
            (SELECT project_id, max(record_id) AS rid FROM projects GROUP BY project_id) latest
            ON latest.rid=p.record_id ORDER BY p.project_id
        """)]
    if retry_errors:
        previous = json.loads(Path(output).read_text(encoding='utf-8'))
        identified = {safe_url(asset['url']) for project in previous['projects'] for asset in project.get('attachment', {}).get('files', [])}
        missed = [page['url'] for page in previous['pages'] if any(
            not asset['in_bid'] and urlsplit(asset['url']).hostname == 'content.freelancehunt.com'
            and urlsplit(asset['url']).path.startswith('/project/') and asset['url'] not in identified for asset in page['candidates'])]
        queue = list(dict.fromkeys([item['url'] for item in previous['errors']] + missed))
        output = Path(output).with_name('known-projects-retry.json')
    result = {'started_at': now(), 'mode': 'known_projects', 'queued': len(queue),
              'projects': [], 'pages': [], 'errors': [], 'complete': False}
    output = Path(output)
    checkpoint(output, result)
    def raw_page(raw):
        soup = BeautifulSoup(raw['html'], 'html.parser')
        main = soup.select_one('main') or soup
        for node in main.select('script,style,noscript,input,textarea'):
            node.decompose()
        candidates = []
        for node in main.select('a[href],video,source,iframe'):
            url = node.get('href') or node.get('src') or ''
            target = parse_qs(urlsplit(url).query).get('url', [url])[0] if urlsplit(url).path.endswith('/out') else url
            host = urlsplit(target).hostname or ''
            if (host == 'content.freelancehunt.com' or node.name in ('video','source','iframe')
                    or host in ('youtube.com','www.youtube.com','youtu.be','drive.google.com','dropbox.com','www.dropbox.com')):
                candidates.append({'tag': node.name, 'url': safe_url(target), 'text': node.get_text(' ', strip=True)[:200],
                                   'class': node.get('class', []), 'download': node.get('download'),
                                   'in_bid': node.find_parent('article', class_='bid') is not None})
        result['pages'].append({'url': safe_url(raw['url']), 'status_codes': raw.get('document_statuses', []),
                                'load': raw.get('load'), 'candidates': candidates,
                                'title': soup.title.get_text() if soup.title else None,
                                'responses': [{'url':safe_url(r['url']), 'status':r['status'], 'type':r.get('content_type')} for r in raw.get('responses', [])]})
        checkpoint(output, result)
    def saved(project):
        result['projects'].append(project)
        try:
            save_project([project], database)
            print(f"Saved project {project['project_id']}: files={len(project['attachment']['downloads'])}, complete={project['attachment']['complete']}", flush=True)
        except Exception as error:
            result['errors'].append({'url':project['url'], 'stage':'save', 'error':type(error).__name__, 'message':str(error)[:500]})
            print(f"Save error: {project['project_id']} {type(error).__name__}", flush=True)
        checkpoint(output, result)
    def failed(url, error):
        result['errors'].append({'url':safe_url(url), 'stage':'shot', 'error':type(error).__name__, 'message':str(error)[:500]})
        checkpoint(output, result)
        print(f"Project error: {safe_url(url)} {type(error).__name__}", flush=True)
    with shot_session(profile_id=profile_id) as collect:
        collect(queue, on_result=saved, on_error=failed, on_raw=raw_page)
    result.update(complete=not result['errors'] and all(p['attachment']['complete'] for p in result['projects']), finished_at=now())
    checkpoint(output, result)
    return result


def collect_known_freelancers(*, database=DATABASE, profile_id=0, limit=None):
    folder = Path(__file__).resolve().parents[1] / 'state' / 'freelancers-run'
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / 'state.json'
    if output.exists():
        state = json.loads(output.read_text(encoding='utf-8'))
    else:
        with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)) as db:
            urls = [r[0] for r in db.execute('SELECT DISTINCT url FROM freelancers ORDER BY url')]
        queue, invalid = [], []
        for u in urls:
            try:
                queue.append('https://freelancehunt.com/freelancer/' + freelancer_url(u)[1] + '.html')
            except ValueError:
                invalid.append(u)
        queue = list(dict.fromkeys(queue))
        state = {'started_at': now(), 'queue': queue, 'invalid_urls':invalid, 'done': {}, 'errors': {}, 'complete': False}
    pending = [u for u in state['queue'] if u not in state['done']]
    if limit is not None:
        pending = pending[:limit]
    checkpoint(output, state)
    with shot_session(profile_id=profile_id) as collect:
        for url in pending:
            username = freelancer_url(url)[1]
            filename = 'profile-' + quote(username, safe='')
            def raw_page(raw):
                soup = BeautifulSoup(raw['html'], 'html.parser')
                section = soup.select_one('#portfolio-items')
                checkpoint(folder / (filename + '-page.json'), {
                    'url':safe_url(raw['url']), 'statuses':raw.get('document_statuses'),
                    'load':raw.get('load'), 'portfolio_html':str(section) if section else None})
            try:
                data = collect(url, kind='freelancer', on_raw=raw_page)
                checkpoint(folder / (filename + '.json'), data)
                rid = save_freelancer(data, database)
                portfolio = data['portfolio']
                state['done'][url] = {'record_id':rid, 'works':portfolio['collected_count'],
                    'links':portfolio['linked_count'], 'portfolio_complete':portfolio['complete'],
                    'reviews_complete':data['reviews']['complete'], 'links_complete':portfolio['links_complete']}
                state['errors'].pop(url,None)
                print(f"Freelancer {len(state['done'])}/{len(state['queue'])}: {username}, works={portfolio['collected_count']}, links={portfolio['linked_count']}, links_complete={portfolio['links_complete']}, reviews_complete={data['reviews']['complete']}",flush=True)
            except Exception as error:
                state['errors'][url] = {'type':type(error).__name__,'message':str(error)[:500]}
                print(f"Freelancer error: {username} {type(error).__name__}: {str(error)[:150]}",flush=True)
            state['updated_at'] = now()
            checkpoint(output,state)
    state['visited_all'] = len(state['done']) + len(state['errors']) == len(state['queue'])
    state['complete'] = len(state['done']) == len(state['queue']) and not state['errors'] and all(
        x.get('links_complete') and x.get('reviews_complete') for x in state['done'].values())
    checkpoint(output,state)
    return state


def group_categories(database, group_id):
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute('SELECT category_id FROM categories WHERE group_id=? ORDER BY category_id', (group_id,)).fetchall()
    return [row[0] for row in rows]


def now():
    return datetime.now(timezone.utc).isoformat()


def checkpoint(output, result):
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix('.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    for attempt in range(6):
        try:
            temporary.replace(output)
            break
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.1 * 2**attempt)  # Краткая блокировка Windows не должна терять уже сохранённый результат.




def pending_entities(database, kind, project_ids=None, missing_links=None):
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        scope = None
        if project_ids is not None:
            if not project_ids:
                return []
            placeholders = ','.join('?' for _ in project_ids)
            if kind == 'employer':
                rows = db.execute(f'SELECT e.url FROM employers e JOIN project_employers pe ON pe.employer_id=e.record_id WHERE pe.project_id IN ({placeholders})', project_ids)
            else:
                rows = db.execute(f'SELECT f.url FROM freelancers f JOIN bids b ON b.freelancer_id=f.record_id WHERE b.project_id IN ({placeholders})', project_ids)
            role = 'employer' if kind == 'employer' else 'freelancer'
            scope = set()
            for row in rows:
                try:
                    scope.add(profile_url(row[0], role))
                except (ValueError, IndexError):
                    pass
        if kind == 'showcase':
            rows = db.execute("SELECT s.source_work_id,s.source_url,f.url FROM showcase s LEFT JOIN freelancers f ON f.record_id=s.freelancer_record_id ORDER BY s.record_id").fetchall()
            selected = {}
            for identity,url,owner in rows:
                try:
                    if scope is None or owner and profile_url(owner,'freelancer') in scope:
                        if url or identity not in selected:
                            selected[identity] = url
                except (ValueError, IndexError):
                    continue
            done = {r[0] for r in db.execute("SELECT source_id FROM file_collections WHERE kind='showcase'")}
            if missing_links is not None:
                missing_links.extend(identity for identity,url in selected.items() if not url and identity not in done)
            return [{'kind':kind, 'target':url} for identity,url in selected.items() if url and identity not in done]
        table = 'freelancers' if kind == 'freelancer' else 'employers'
        columns = {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
        rows = db.execute(f"SELECT url,{ 'data_json' if 'data_json' in columns else 'NULL'} FROM {table} ORDER BY record_id").fetchall()
    urls, done = {}, set()
    for url, payload in rows:
        try:
            canonical = profile_url(url, kind)
        except (ValueError, IndexError):
            continue
        if scope is not None and canonical not in scope:
            continue
        urls[canonical] = canonical
        if payload:
            data = json.loads(payload)
            if data.get('observed_at') and data.get('url'):
                done.add(canonical)  # Уже снятый профиль не новый; неполнота остаётся в его JSON.
    return [{'kind':kind, 'target':url} for url in urls if url not in done]


def monitor(*, database=DATABASE, workers=10, interval=300, cycles=None, headless=True):
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError('Expected 1 to 256 workers')
    if cycles is not None and (type(cycles) is not int or cycles <= 0):
        raise ValueError('Expected positive cycle count')
    if interval < 0:
        raise ValueError('Interval must not be negative')
    folder = Path(__file__).resolve().parents[1] / 'state/monitor'
    folder.mkdir(parents=True, exist_ok=True)
    stop_file = folder / 'STOP'
    ready, unavailable = available_profiles(range(workers))
    if not ready:
        raise RuntimeError('No available profiles')
    categories = group_categories(database, GROUP_ID)
    if not categories:
        raise RuntimeError('No categories in group')
    state = {'started_at':now(), 'pid':os.getpid(), 'active_profiles':ready, 'unavailable_profiles':unavailable,
             'cycle':0, 'saved':{}, 'errors':[], 'running':True}
    def record(event):
        kind = event['job']['kind']
        if 'data' not in event:
            state['errors'].append(event)
        else:
            data = event['data']
            try:
                if kind == 'project':
                    save_project([data], database)
                elif kind == 'freelancer':
                    save_freelancer(data, database)
                elif kind == 'employer':
                    save_employer(data, database)
                elif kind == 'showcase':
                    save_showcase(data, database=database)
                incomplete = (kind == 'showcase' and not data.get('complete')
                              or kind in ('freelancer','employer') and not data.get('reviews',{}).get('complete')
                              or kind == 'freelancer' and not data.get('portfolio',{}).get('links_complete'))
                if incomplete:
                    state.setdefault('incomplete',[]).append(event['job'])
                state['saved'][kind] = state['saved'].get(kind, 0) + 1
                print(f"Saved {kind} profile={event['profile_id']} {event['job']['target']}", flush=True)
            except Exception as error:
                state['errors'].append({'job':event['job'], 'stage':'save', 'error':type(error).__name__, 'message':str(error)[:500]})
        state['updated_at'] = now()
        checkpoint(folder/'state.json',state)
    import msvcrt
    lock = (folder/'monitor.lock').open('a+b')
    lock.seek(0)
    if not lock.read(1):
        lock.write(b'0')
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        raise RuntimeError('Monitor is already running')
    checkpoint(folder/'state.json', state)
    print(f'Monitor profiles={ready}; unavailable={unavailable}',flush=True)
    try:
        with shot_pool(profile_ids=tuple(ready), headless=headless) as run:
            while not stop_file.exists() and (cycles is None or state['cycle'] < cycles):
                state['cycle'] += 1
                state['errors'] = []
                state['saved'] = {}
                state['incomplete'] = []
                print(f"Cycle {state['cycle']}: first page", flush=True)
                events = list(run([{'kind':'projects','target':categories}]))
                event = events[0]
                if 'data' in event:
                    projects = event['data']
                    save_projects(projects, database)
                    state['projects'] = len(projects)
                    project_ids = [int(p['url'].rsplit('/',1)[-1].split('.')[0]) for p in projects]
                    stages = [('project',[{'kind':'project','target':p} for p in projects]),
                              ('freelancer',None), ('showcase',None), ('employer',None)]
                    for kind,jobs in stages:
                        if stop_file.exists():
                            break
                        missing = []
                        jobs = pending_entities(database,kind,project_ids=project_ids,missing_links=missing) if jobs is None else jobs
                        if kind == 'showcase':
                            state['works_without_url'] = missing
                        state.update(stage=kind, queued=len(jobs))
                        checkpoint(folder/'state.json',state)
                        print(f"Cycle {state['cycle']} {kind}: {len(jobs)} queued",flush=True)
                        for result in run(jobs):
                            record(result)
                else:
                    record(event)
                checkpoint(folder/f"cycle-{state['cycle']}-{int(time.time())}.json",state)
                state['stage'] = 'waiting'
                checkpoint(folder/'state.json',state)
                deadline = time.monotonic()+interval
                while time.monotonic() < deadline and not stop_file.exists() and (cycles is None or state['cycle'] < cycles):
                    time.sleep(min(1, max(0,deadline-time.monotonic())))
    finally:
        lock.close()
        state.update(running=False, stopped_at=now())
        checkpoint(folder/'state.json',state)
    return state


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='Ссылки проектов по всем категориям группы 8.')
    parser.add_argument('--monitor', action='store_true')
    parser.add_argument('--headed', action='store_true')
    parser.add_argument('--interval', type=int, default=300)
    parser.add_argument('--cycles', type=int)
    parser.add_argument('--profile', type=int, default=0, choices=range(MAX_WORKERS))
    parser.add_argument('--resume-group', action='store_true')
    parser.add_argument('--group-projects', action='store_true')
    parser.add_argument('--workers', type=int, default=10, choices=range(1, MAX_WORKERS + 1))
    parser.add_argument('--freelancers', action='store_true')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--known', action='store_true')
    parser.add_argument('--retry-errors', action='store_true')
    args = parser.parse_args()
    if args.monitor:
        monitor(workers=args.workers, interval=args.interval, cycles=args.cycles, headless=not args.headed)
        sys.exit(0)
    if args.group_projects:
        result = collect_group_projects(workers=args.workers, resume=args.resume_group)
        print(json.dumps({'saved':len(result['saved']),'errors':len(result['errors']),'complete':result['complete']}))
        sys.exit(0)
    if args.freelancers:
        result = collect_known_freelancers(profile_id=args.profile, limit=args.limit)
        print(json.dumps({'done':len(result['done']),'total':len(result['queue']),'errors':len(result['errors']),'complete':result['complete']}))
        sys.exit(0)
    if args.retry_errors and not args.known:
        parser.error('--retry-errors requires --known')
    output = OUTPUT.with_name('known-projects-run.json') if args.known else OUTPUT
    result = main(profile_id=args.profile, known=args.known, output=output, retry_errors=args.retry_errors)
    if args.retry_errors:
        output = output.with_name('known-projects-retry.json')
    print(json.dumps({'projects': len(result['projects']), 'complete': result['complete'],
                      'output': str(output)}, ensure_ascii=False))
