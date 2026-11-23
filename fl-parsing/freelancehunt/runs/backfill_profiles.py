import argparse
import json
import os
import sys
import time
from pathlib import Path
from ..runs.main import DATABASE, pending_entities, checkpoint, now, monitor
from ..shots import shot_pool, available_profiles
from ..profiles import MAX_WORKERS, worker_ids
from ..save_employer import save_employer
from ..save_freelancer import save_freelancer

FOLDER = Path(__file__).resolve().parents[1] / 'state/backfill-profiles'


def backfill(*, database=DATABASE, workers=10, passes=2, headless=True):
    FOLDER.mkdir(parents=True, exist_ok=True)
    ready, unavailable = available_profiles(worker_ids(workers=workers))
    if not ready:
        raise RuntimeError('No available profiles')
    state = {'started_at':now(), 'pid':os.getpid(), 'running':True, 'saved':{}, 'errors':[],
             'active_profiles':ready, 'unavailable_profiles':unavailable}
    checkpoint(FOLDER/'state.json',state)
    try:
        with shot_pool(profile_ids=tuple(ready),headless=headless) as run:
            for attempt in range(1,passes+1):
                state['pass'] = attempt
                state['errors'] = []
                for kind,save in [('employer',save_employer),('freelancer',save_freelancer)]:
                    if (FOLDER/'STOP').exists():
                        return state
                    jobs = pending_entities(database,kind)
                    state.update(stage=kind,queued=len(jobs))
                    checkpoint(FOLDER/'state.json',state)
                    print(f'Pass {attempt}: {kind}, missing={len(jobs)}',flush=True)
                    for event in run(jobs):
                        if 'data' in event:
                            try:
                                rid = save(event['data'],database)
                                state['saved'][kind] = state['saved'].get(kind,0)+1
                                print(f"Saved {kind} #{rid}: {event['job']['target']}",flush=True)
                            except Exception as error:
                                event = {'job':event['job'],'error':type(error).__name__,'message':str(error)[:500]}
                        if 'error' in event:
                            state['errors'].append(event)
                            print(f"Error {kind}: {event['job']['target']} {event.get('message','')[:160]}",flush=True)
                        state['updated_at'] = now()
                        checkpoint(FOLDER/'state.json',state)
                state['remaining'] = {kind:len(pending_entities(database,kind)) for kind in ('employer','freelancer')}
                checkpoint(FOLDER/f'pass-{attempt}-{int(time.time())}.json',state)
                if not any(state['remaining'].values()):
                    break
        state['complete'] = not any(state.get('remaining',{'unknown':1}).values())
    finally:
        state.update(running=False,finished_at=now())
        checkpoint(FOLDER/'state.json',state)
    return state


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--workers',type=int,choices=range(1, MAX_WORKERS + 1),default=10)
    parser.add_argument('--passes',type=int,choices=range(1,6),default=2)
    parser.add_argument('--then-monitor',action='store_true')
    parser.add_argument('--headed',action='store_true')
    args=parser.parse_args()
    result=backfill(workers=args.workers,passes=args.passes,headless=not args.headed)
    if args.then_monitor and not (FOLDER/'STOP').exists():
        print('Backfill passes finished; remaining='+json.dumps(result.get('remaining')),flush=True)
        monitor(workers=args.workers,headless=not args.headed)
