// Resumable category-wide discovery and detail enrichment; no scheduler.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {atomic,immutableGzip,read,jobId,launchHubBrowser} from './collect.mjs';

export function initialState(scope){
  if(!Array.isArray(scope.routes)||!scope.routes.length||scope.min_action_interval_ms<12000)throw Error('Invalid scope');
  if(new Set(scope.routes.map(r=>r.id)).size!==scope.routes.length)throw Error('Duplicate route IDs');
  return {schema_version:3,started_at:new Date().toISOString(),scope,routes:scope.routes.map(r=>({...r,next_page:1,pages:[],status:'pending',attempts:{}})),items:[],blocked:null};
}
export function searchUrl(route){
  const u=new URL('https://www.upwork.com/nx/search/jobs/');
  for(const [k,v] of Object.entries(route.params))u.searchParams.set(k,String(v));
  u.searchParams.set('page',String(route.next_page));return u.href;
}
export function commitSearch(state,raw,file){
  const route=state.routes.find(r=>r.id===raw.route_id);if(!route)throw Error('Unknown route');
  if(route.pages.some(p=>p.page===raw.page))return;
  if(raw.page!==route.next_page)throw Error('Out-of-order search observation');
  const ids=raw.cards.map(c=>jobId(c.url));
  if(new Set(ids).size!==ids.length)throw Error('Duplicate IDs inside one page');
  // Whole-page repetition signals stale hydration, a page cap, or changed routing.
  if(ids.length&&route.pages.some(p=>JSON.stringify(p.ids)===JSON.stringify(ids)))throw Error('Repeated page: coverage not complete');
  route.pages.push({page:raw.page,observed_at:raw.observed_at,raw_file:file,ids,pagination:raw.pagination});
  for(const card of raw.cards){
    const id=jobId(card.url);let item=state.items.find(i=>i.job_id===id);
    if(!item){item={...card,job_id:id,status:'pending',attempts:0,discoveries:[]};state.items.push(item);}
    item.discoveries.push({route_id:route.id,page:raw.page,observed_at:raw.observed_at,raw_file:file,position:card.position});
  }
  if(raw.pagination.has_next===false){
    route.status=raw.pagination.total_pages>=500?'page_cap_reached':'search_exhausted';route.ended_at=raw.observed_at;
    if(route.status==='page_cap_reached'&&!route.allow_page_cap)throw Error('Route reached page cap; further partition required: '+route.id);
  }
  else if(raw.pagination.has_next===true){route.next_page++;route.status='pending';}
  else {route.status='pagination_unknown';throw Error('Cannot establish pagination end; coverage remains incomplete');}
}
export function recoverCrawl(state,rawDir){
  const raws=[];
  for(const name of fs.existsSync(rawDir)?fs.readdirSync(rawDir).filter(n=>/\.json(?:\.gz)?$/.test(n)):[]){
    const buf=fs.readFileSync(path.join(rawDir,name));
    if(crypto.createHash('sha256').update(buf).digest('hex')!==name.split('.')[0])throw Error('Raw integrity failure: '+name);
    const raw=read(path.join(rawDir,name));
    raws.push({observed_at:raw.observed_at||'',file:path.join('raw',name)});
  }
  raws.sort((a,b)=>a.observed_at.localeCompare(b.observed_at));
  for(const {file} of raws){
    const raw=read(path.join(rawDir,path.basename(file)));
    if(raw.kind==='search'&&raw.route_id)commitSearch(state,raw,file);
    if(raw.kind==='detail'&&raw.capture_completeness){
      const item=state.items.find(i=>i.job_id===raw.job_id);if(!item)continue;
      if(jobId(raw.url)!==item.job_id||!raw.main_text.includes('Summary')||!raw.main_text.includes('About the client'))throw Error('Invalid detail identity/sections');
      // Intermediate snapshots are evidence, not completion of enrichment.
      item.raw_file=file;item.observed_at=raw.observed_at;
      if(raw.capture_completeness.expansion_finished){
        item.status=raw.capture_completeness.unresolved.length?'partial':'captured';
        item.capture_version=raw.capture_version||1;
        if(item.capture_version<2&&raw.aria_snapshot?.includes('button "Jobs in progress"')){item.status='pending';item.enrichment_reason='Jobs in progress section was not expanded by capture v1';}
      }
    }
    if(raw.kind==='unavailable'){
      const item=state.items.find(i=>i.job_id===raw.job_id);if(item){item.status='unavailable';item.last_error=raw.message;}
    }
  }
  for(const item of state.items)if(item.status==='in_progress')item.status=item.attempts>=state.scope.max_attempts?'exhausted':'pending';
  return state;
}
export function coverage(state){
  const statuses={};for(const item of state.items)statuses[item.status]=(statuses[item.status]||0)+1;
  return {scope:state.scope.approved_scope,updated_at:new Date().toISOString(),run_status:state.run_status||'idle',phase:state.phase||null,unique_ids:state.items.length,statuses,
    routes:state.routes.map(r=>({id:r.id,status:r.status,pages:r.pages.length,next_page:r.next_page,unique_ids:new Set(r.pages.flatMap(p=>p.ids)).size})),
    reachable_search_exhausted:state.routes.every(r=>r.status==='search_exhausted'),
    all_discovered_details_captured:state.items.length>0&&state.items.every(i=>i.status==='captured'),
    full_upwork_database_export:false,blocked:state.blocked,caveat:state.scope.coverage_caveat};
}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
export async function runCrawl(state,driver,save,store,{actionBudget=Infinity,stopAfter=Infinity,phase='all'}={}){
  let captures=0,actions=0;
  const now=()=>driver.now?driver.now():Date.now();
  async function action(kind,target,fn){
    if(driver.shouldStop?.())throw Object.assign(Error('Requested checkpoint stop'),{checkpoint:true});
    if(actions>=actionBudget)throw Object.assign(Error('Action budget reached; resume same run'),{checkpoint:true});
    await driver.wait(Math.max(0,state.scope.min_action_interval_ms-(now()-(state.last_action_ms||0))));
    state.last_action_ms=now();actions++;save();
    driver.log({kind,started_at:new Date(state.last_action_ms).toISOString(),target});
    return fn();
  }
  try{
    while(true){
      const searchPending=state.routes.some(r=>r.status==='pending');
      const discoveryFirst=phase==='discovery'||(phase==='all'&&state.scope.discovery_first&&searchPending);
      const item=discoveryFirst?null:state.items.find(i=>i.status==='pending'&&i.attempts<state.scope.max_attempts);
      if(item){
        // Reserve an action before consuming an attempt.
        if(actions>=actionBudget)break;
        item.status='in_progress';item.attempts++;save();
        try{await action('detail_navigation',item.job_id,()=>driver.navigate('https://www.upwork.com/jobs/'+item.job_id+'/'));}
        catch(e){if(!e.unavailable)throw e;item.status='unavailable';item.last_error=e.message;store({kind:'unavailable',job_id:item.job_id,observed_at:new Date().toISOString(),message:e.message});save();continue;}
        const snapshot=async completeness=>{
          const raw=await driver.detail(item,completeness);const f=store(raw);
          item.raw_file=f;item.observed_at=raw.observed_at;save();return raw;
        };
        await snapshot({expansion_finished:false,unresolved:['expansion_not_finished']});
        // Every click is restricted to content expansion controls; no form submissions.
        let expansions=0;
        while(true){
          const next=await driver.nextExpansion();if(!next)break;
          if(expansions>=1000)throw Error('Expansion safety ceiling reached; inspect partial data');
          await action('content_expansion',next.label,()=>driver.expand(next));expansions++;
          await snapshot({expansion_finished:false,unresolved:['expansion_not_finished'],expansions});
        }
        const {unresolved,unavailable}=await driver.unresolved();
        await snapshot({expansion_finished:true,unresolved,unavailable,expansions,history_scope:'all reachable history controls on this job page; external contracts not opened'});
        item.status=unresolved.length?'partial':'captured';save();captures++;
        if(captures>=stopAfter)break;
        continue;
      }
      if(phase==='details')break;
      const route=state.routes.find(r=>r.status==='pending');if(!route)break;
      if(actions>=actionBudget)break;
      const key=String(route.next_page);route.attempts[key]||=0;
      if(route.attempts[key]>=state.scope.max_attempts)throw Error('Search attempts exhausted for '+route.id+' page '+key);
      route.attempts[key]++;save();
      await action('search_navigation',searchUrl(route),()=>driver.navigate(searchUrl(route)));
      const raw=await driver.search(route);const file=store(raw);
      commitSearch(state,raw,file);save();
    }
  }catch(e){
    if(e.checkpoint){state.last_stop=e.message;}
    else{state.blocked={at:new Date().toISOString(),reason:e.message};store({kind:'error',observed_at:new Date().toISOString(),...state.blocked});}
    for(const item of state.items)if(item.status==='in_progress'){
      if(e.checkpoint)item.attempts--; // A planned checkpoint is not a failed attempt.
      item.status=item.attempts>=state.scope.max_attempts?'exhausted':'pending';
    }
    save();if(!e.checkpoint)throw e;
  }
  return coverage(state);
}

export function browserDriver(page,log,checkLease=()=>{}){
  const main=()=>page.locator('main');
  let openedInProgress=false;
  return {
    wait:sleep,log,
    async navigate(url){
      openedInProgress=false;
      const u=new URL(url);if(u.hostname!=='www.upwork.com'||u.protocol!=='https:')throw Error('Non-Upwork URL rejected');
      checkLease();
      const response=await page.goto(url,{waitUntil:'domcontentloaded',timeout:45000});
      const title=await page.title();const safe=new URL(page.url());for(const k of [...safe.searchParams.keys()])if(k.startsWith('__'))safe.searchParams.delete(k);
      log({kind:'response',at:new Date().toISOString(),url:safe.href,http_status:response?.status()??null,title});
      if([401,403,429].includes(response?.status())||/challenge|just a moment|access denied|трохи зачекайте|подождите/i.test(title)||/\/login/.test(page.url()))throw Error('Access blocked: '+title);
      if([404,410].includes(response?.status()))throw Object.assign(Error('Job unavailable: HTTP '+response.status()),{unavailable:true});
    },
    async search(route){
      await page.waitForFunction(()=>{const ns=[...document.querySelectorAll('article[data-test="JobTile"]')];return ns.length>0&&ns.every(n=>/\/jobs\/.*~0\d+/.test(n.querySelector('h2 a')?.getAttribute('href')||''));},null,{timeout:25000});
      const cards=await page.locator('article[data-test="JobTile"]').evaluateAll(ns=>ns.map(n=>({job_uid:n.getAttribute('data-ev-job-uid'),title:n.querySelector('h2 a').innerText,url:n.querySelector('h2 a').href,position:n.getAttribute('data-ev-position'),page:n.getAttribute('data-ev-page_number'),raw_text:n.innerText,description:n.querySelector('[data-test~="JobDescription"]')?.innerText||null})));
      const current=new URL(page.url());
      for(const [k,v] of Object.entries(route.params))if(current.searchParams.get(k)!==v)throw Error('Search route redirected/changed: '+k);
      if(Number(current.searchParams.get('page')||1)!==route.next_page)throw Error('Search page redirected');
      if(cards.some(c=>c.page&&Number(c.page)!==route.next_page))throw Error('Stale page marker');
      const next=page.getByRole('button',{name:'Next page',exact:true}).or(page.getByRole('link',{name:'Next page',exact:true}));
      const n=await next.count();let hasNext=null;
      if(n===1)hasNext=!(await next.isDisabled())&&(await next.getAttribute('aria-disabled'))!=='true';
      // Absence is ambiguous: do not silently mark an incomplete page as the end.
      const paging=(await main().innerText()).match(/Current page (\d+) of (\d+)/);
      return {schema_version:3,kind:'search',route_id:route.id,page:route.next_page,method:'hub_anonymous_playwright_dom',observed_at:new Date().toISOString(),url:page.url(),cards,pagination:{has_next:hasNext,next_control_count:n,current_page:paging?Number(paging[1]):null,total_pages:paging?Number(paging[2]):null},aria_snapshot:await main().ariaSnapshot()};
    },
    async detail(item,completeness){
      await main().getByText('Summary',{exact:true}).waitFor({timeout:25000});
      await main().getByText('About the client',{exact:true}).waitFor({timeout:25000});
      if(jobId(page.url())!==item.job_id)throw Error('Detail identity mismatch');
      const text=await main().innerText();
      const headings=await main().getByRole('heading').allTextContents();
      // Title changes are observations; the stable URL ID controls identity.
      const title=headings.find(t=>t.trim()===item.title)?.trim()||headings[0]?.trim();
      if(!title)throw Error('Detail heading missing');
      return {schema_version:3,capture_version:2,kind:'detail',method:'hub_anonymous_playwright_dom',job_id:item.job_id,job_uid:item.job_uid,title,card_title:item.title,requested_url:item.url,url:page.url(),observed_at:new Date().toISOString(),main_text:text,aria_snapshot:await main().ariaSnapshot(),links:await main().locator('a').evaluateAll(ns=>ns.map(n=>({text:n.innerText,href:n.getAttribute('href')}))),capture_completeness:{...completeness,jobs_in_progress_checked:openedInProgress}};
    },
    async nextExpansion(){
      if(!openedInProgress){
        const ip=main().getByRole('button',{name:'Jobs in progress',exact:true});
        if(await ip.count()===1&&await ip.isVisible()){
          const alreadyOpen=await ip.evaluate(n=>Boolean(n.nextElementSibling&&n.nextElementSibling.getBoundingClientRect().height>0));
          if(!alreadyOpen)return {locator:ip,label:'Jobs in progress',section:'in_progress'};
        }
        openedInProgress=true;
      }
      // The live history control is also an anchor named "View more", with
      // count rendered separately. Its observed href is javascript: (UI handler).
      const history=main().getByRole('link',{name:'View more',exact:true});
      if(await history.count()===1&&await history.isVisible()&&await history.getAttribute('href')==='javascript:')return {locator:history,label:'View more (history)'};
      // Verified labels from saved ARIA: View more (N) and more. Never click generic links.
      for(const pattern of [/^View more \(\d+\)$/i,/^more$/i]){
        const buttons=main().getByRole('button',{name:pattern});
        for(let i=0;i<await buttons.count();i++){const locator=buttons.nth(i);if(await locator.isVisible()&&await locator.isEnabled())return {locator,label:(await locator.innerText()).trim()};}
      }
      return null;
    },
    async expand(target){
      checkLease();
      const before=await main().innerText();await target.locator.click({timeout:10000});
      await page.waitForFunction(previous=>document.querySelector('main')?.innerText!==previous,before,{timeout:15000});
      if(target.section==='in_progress')openedInProgress=true;
      const title=await page.title();if(/challenge|just a moment|трохи зачекайте/i.test(title))throw Error('Challenge during expansion');
    },
    async unresolved(){
      const text=await main().innerText();const unresolved=[],unavailable=[];
      if(/View more \(\d+\)/i.test(text))unresolved.push('history_control_remains');
      if(/Upgrade your membership to see the bid range/i.test(text))unavailable.push('bid_range_requires_membership');
      return {unresolved,unavailable};
    }
  };
}
async function cli(){
  const a={};for(let i=2;i<process.argv.length;i+=2)a[process.argv[i].replace(/^--/,'')]=process.argv[i+1];
  if(!a.run)throw Error('--run is required');
  const root=path.dirname(fileURLToPath(import.meta.url)),dir=path.resolve(a.run);fs.mkdirSync(dir,{recursive:true});
  const stateFile=path.join(dir,'queue.json');const rawDir=path.join(dir,'raw');
  const scope=read(a.scope||path.join(root,'collection-scope.json'));
  const state=fs.existsSync(stateFile)?recoverCrawl(read(stateFile),rawDir):initialState(scope);
  if(state.schema_version!==3)throw Error('Use a separate crawl run; pilot queue is schema v2');
  if(state.blocked&&a['resume-blocked']!=='true')throw Error('Blocked; restore normal access before explicit resume');
  // A new run must not silently sidestep a known browser challenge in the pilot.
  const prior=path.join(root,'runs/cli-20260925-01/queue.json');
  if(!fs.existsSync(stateFile)&&fs.existsSync(prior)&&read(prior).blocked&&a['resume-blocked']!=='true')throw Error('Prior access challenge unresolved; restore normal access before --resume-blocked');
  const lock=path.join(root,'../data/upwork/full-crawl.lock');fs.mkdirSync(path.dirname(lock),{recursive:true});
  if(fs.existsSync(lock)){
    const old=read(lock);try{process.kill(old.pid,0);throw Error('Another crawler is active');}catch(e){if(e.code!=='ESRCH')throw e;}
    fs.unlinkSync(lock);
  }
  fs.writeFileSync(lock,JSON.stringify({pid:process.pid,run:dir}),{flag:'wx'});
  let page,session,stopRequested=false;
  process.on('SIGINT',()=>{stopRequested=true;});process.on('SIGTERM',()=>{stopRequested=true;});
  const save=()=>{
    atomic(stateFile,state);const summary=coverage(state);atomic(path.join(dir,'coverage.json'),summary);
    const escape=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
    const status=`<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="20"><title>Video & Animation — collection</title><style>body{font:17px system-ui;max-width:1000px;margin:40px auto;background:#f4f6f4;color:#14352a}table{border-collapse:collapse;background:white;width:100%}td,th{padding:12px;border-bottom:1px solid #ddd;text-align:left}pre{white-space:pre-wrap}</style><h1>Video & Animation</h1><p>Updated ${escape(summary.updated_at)} · ${escape(summary.run_status)} · ${escape(summary.phase)}</p><h2>${summary.unique_ids} unique IDs saved</h2><p>Details expanded: ${summary.statuses.captured||0}; pending: ${summary.statuses.pending||0}; partial: ${summary.statuses.partial||0}; unavailable: ${summary.statuses.unavailable||0}.</p><p>Reference category count: ${state.scope.reference_count||'unknown'}. Live counts change. This is not a claim of complete coverage.</p><table><tr><th>Route</th><th>Pages saved</th><th>IDs</th><th>Status</th></tr>${summary.routes.map(r=>`<tr><td>${escape(r.id)}</td><td>${r.pages}</td><td>${r.unique_ids}</td><td>${escape(r.status)}</td></tr>`).join('')}</table><p>Refreshes every 20 seconds. A stale update time can indicate a stopped process; check the recorded PID and logs.</p><pre>${escape(summary.blocked?JSON.stringify(summary.blocked,null,2):'No recorded blocking error')}</pre><p><a href="coverage.json">Coverage JSON</a> · <a href="queue.json">Queue</a></p>`;
    fs.writeFileSync(path.join(dir,'progress.html.tmp'),status,'utf8');fs.renameSync(path.join(dir,'progress.html.tmp'),path.join(dir,'progress.html'));
  };
  try{
    state.blocked=null;state.run_status='running';state.phase=a.phase||'all';state.pid=process.pid;save();
    session=await launchHubBrowser(a['route-file'],a.runtime);
    page=session.page;
    const log=event=>fs.appendFileSync(path.join(dir,'navigation.jsonl'),JSON.stringify(event)+'\n');
    const budget=a['action-budget']?Number(a['action-budget']):Infinity;
    const stop=a['stop-after']?Number(a['stop-after']):Infinity;
    if(!(budget>0)||!(stop>0))throw Error('Budgets must be positive');
    const driver=browserDriver(page,log,session.checkLease);driver.shouldStop=()=>stopRequested||fs.existsSync(path.join(dir,'STOP'));
    const store=raw=>{
      const disk=fs.statfsSync(dir);if(disk.bavail*disk.bsize<1073741824)throw Error('Less than 1 GiB disk space remains; stopped safely');
      const f=path.relative(dir,immutableGzip(rawDir,raw));
      if(raw.kind==='search'||raw.capture_completeness?.expansion_finished)console.log(JSON.stringify({at:raw.observed_at,kind:raw.kind,route:raw.route_id,page:raw.page,job_id:raw.job_id}));
      return f;
    };
    const result=await runCrawl(state,driver,save,store,{actionBudget:budget,stopAfter:stop,phase:state.phase});
    state.run_status='stopped';save();console.log(JSON.stringify({...result,run_status:state.run_status}));
  }catch(e){state.run_status='blocked';state.blocked||={at:new Date().toISOString(),reason:e.message};save();throw e;}
  finally{if(page)await page.close().catch(()=>{});if(session)await session.close().catch(()=>{});fs.unlinkSync(lock);}
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url))cli().then(()=>process.exit(0),e=>{console.error(e.message);process.exit(1);});
