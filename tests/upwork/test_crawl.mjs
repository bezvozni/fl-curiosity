import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {read,immutable,immutableGzip} from '../../upwork/collect.mjs';
import {initialState,searchUrl,commitSearch,recoverCrawl,coverage,runCrawl} from '../../upwork/crawl.mjs';
const repoRoot=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const stateRoot=path.join(repoRoot,'data/tmp/tests');fs.mkdirSync(stateRoot,{recursive:true});
const scope=read(path.join(repoRoot,'upwork/collection-scope.json'));
const pilot=read(path.join(repoRoot,'tests/fixtures/upwork/runs/slow-2026-09-25T14-56-44-126Z/queue.json'));
const cards=pilot.items.slice(0,3);
const subset={...scope,discovery_first:false,routes:scope.routes.slice(0,2)};

function fake(state,{fail=false,expand=false}={}){
  let clock=1790351834254,expansionPending=false;const logs=[],snapshots=[];
  const driver={now:()=>clock,wait:async ms=>{clock+=ms;},log:e=>logs.push(e),
    navigate:async()=>{if(fail)throw Error('Challenge');expansionPending=expand;},
    search:async r=>({kind:'search',route_id:r.id,page:r.next_page,observed_at:new Date(clock).toISOString(),cards:r.id===subset.routes[0].id?(r.next_page===1?cards.slice(0,2):cards.slice(1,3)):cards.slice(0,2),pagination:{has_next:r.id===subset.routes[0].id&&r.next_page===1}}),
    detail:async(item,c)=>({kind:'detail',job_id:item.job_id,url:item.url,observed_at:new Date(clock).toISOString(),main_text:'Summary\nAbout the client',capture_completeness:c}),
    nextExpansion:async()=>expansionPending?{label:'View more (1)'}:null,
    expand:async()=>{expansionPending=false;},unresolved:async()=>({unresolved:[],unavailable:['bid_range_requires_membership']})};
  return {driver,logs,snapshots,store:raw=>{snapshots.push(structuredClone(raw));return 'raw/'+snapshots.length+'.json';}};
}
test('Approved category-only partition scope starts at page 1',()=>{
  const s=initialState(scope);const u=new URL(searchUrl(s.routes[0]));
  assert.equal(u.searchParams.get('subcategory2_uid'),'1356688570056970240');
  assert.equal(u.searchParams.get('page'),'1');assert.equal(u.searchParams.get('q'),null);
  assert.equal(s.routes.length,8);assert.equal(u.searchParams.has('payment_verified'),false);
  assert.ok(s.routes.every(r=>r.params.subcategory2_uid==='1356688570056970240'));
  assert.ok(s.routes.every(r=>!r.params.q));
});
test('Discovery-first finishes search before reading details',async()=>{
  const s=initialState({...subset,discovery_first:true}),f=fake(s);
  await runCrawl(s,f.driver,()=>{},f.store);
  const firstDetail=f.logs.findIndex(e=>e.kind==='detail_navigation');
  assert.ok(firstDetail>0);assert.ok(f.logs.slice(firstDetail).every(e=>e.kind!=='search_navigation'));
});
test('500-page fallback is reported capped, never exhaustive',()=>{
  const s=initialState(subset);s.routes[0].allow_page_cap=true;
  commitSearch(s,{kind:'search',route_id:s.routes[0].id,page:1,observed_at:'2026-09-25T16:00:00Z',cards,pagination:{has_next:false,total_pages:500}},'raw/capped.json');
  assert.equal(s.routes[0].status,'page_cap_reached');assert.equal(coverage(s).reachable_search_exhausted,false);
});
test('Gzip raw remains immutable and recovers published discovery',()=>{
  const root=stateRoot,dir=fs.mkdtempSync(path.join(root,'test-crawl-'));
  try{
    const s=initialState(subset),rawDir=path.join(dir,'raw');
    const raw={kind:'search',route_id:s.routes[0].id,page:1,observed_at:'2026-09-25T16:00:00Z',cards,pagination:{has_next:false,total_pages:1}};
    const f=immutableGzip(rawDir,raw);assert.deepEqual(read(f),raw);assert.equal(immutableGzip(rawDir,raw),f);
    recoverCrawl(s,rawDir);assert.equal(s.items.length,3);
  }finally{assert.equal(path.dirname(path.resolve(dir)),root);assert.ok(path.basename(dir).startsWith('test-crawl-'));fs.rmSync(dir,{recursive:true});}
});
test('All pages/routes, dedupe across pages, all detail expansions, 15 s actions',async()=>{
  const s=initialState(subset),f=fake(s,{expand:true});
  const report=await runCrawl(s,f.driver,()=>{},f.store);
  assert.equal(report.unique_ids,3);assert.equal(report.statuses.captured,3);
  assert.equal(report.reachable_search_exhausted,true);assert.equal(report.full_upwork_database_export,false);
  assert.equal(f.logs.filter(e=>e.kind==='detail_navigation').length,3);
  assert.equal(f.logs.filter(e=>e.kind==='content_expansion').length,3);
  assert.ok(s.items.some(i=>i.discoveries.length===3));
  for(let i=1;i<f.logs.length;i++)assert.ok(Date.parse(f.logs[i].started_at)-Date.parse(f.logs[i-1].started_at)>=15000);
});
test('Stop after one capture then resume without fetching it again',async()=>{
  const s=initialState(subset),f=fake(s);
  await runCrawl(s,f.driver,()=>{},f.store,{stopAfter:1});
  const first=s.items.find(i=>i.status==='captured').job_id;
  const resumed=fake(s);await runCrawl(s,resumed.driver,()=>{},resumed.store);
  assert.equal(resumed.logs.some(e=>e.kind==='detail_navigation'&&e.target===first),false);
  assert.equal(coverage(s).statuses.captured,3);
});
test('Challenge stops on first action and leaves coverage incomplete',async()=>{
  const s=initialState(subset),f=fake(s,{fail:true});
  await assert.rejects(runCrawl(s,f.driver,()=>{},f.store),/Challenge/);
  assert.equal(f.logs.length,1);assert.equal(s.routes[0].attempts['1'],1);
  assert.equal(coverage(s).reachable_search_exhausted,false);assert.ok(s.blocked);
});
test('Repeated page and unknown pagination cannot imply completion',()=>{
  const s=initialState(subset),r=s.routes[0];
  const raw={kind:'search',route_id:r.id,page:1,observed_at:'2026-09-25T16:00:00Z',cards:cards.slice(0,2),pagination:{has_next:true}};
  commitSearch(s,raw,'raw/a.json');commitSearch(s,raw,'raw/a.json');assert.equal(r.pages.length,1);
  assert.throws(()=>commitSearch(s,{...raw,page:2},'raw/b.json'),/Repeated page/);
  assert.throws(()=>commitSearch(s,{...raw,page:2,cards:cards.slice(2),pagination:{has_next:null}},'raw/c.json'),/pagination/);
  assert.equal(coverage(s).reachable_search_exhausted,false);
});
test('Recover discovery raw published before queue commit, preserve distinct route membership',()=>{
  const root=stateRoot,dir=fs.mkdtempSync(path.join(root,'test-crawl-'));
  try{
    const s=initialState(subset),rawDir=path.join(dir,'raw');
    for(const r of s.routes)immutable(rawDir,{kind:'search',route_id:r.id,page:1,observed_at:'2026-09-25T16:00:00Z',cards:cards.slice(0,2),pagination:{has_next:false}});
    recoverCrawl(s,rawDir);recoverCrawl(s,rawDir);
    assert.equal(s.items.length,2);assert.equal(s.items[0].discoveries.length,2);
    assert.equal(s.routes[0].pages.length,1);
  }finally{assert.equal(path.dirname(path.resolve(dir)),root);assert.ok(path.basename(dir).startsWith('test-crawl-'));fs.rmSync(dir,{recursive:true});}
});
