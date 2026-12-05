// Bounded, read-only Upwork DOM acquisition. Does not launch/close the shared browser.
// The restored CLI owns a separate headless Chrome browser bound to a Hub lease.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {gzipSync,gunzipSync} from 'node:zlib';
export const jobId = value => {
  if (typeof value !== 'string') throw Error('ID must be a string');
  const m = value.match(/~(0[0-9]+)/);
  if (!m) throw Error('Missing stable job ID');
  return `~${m[1]}`;
};
export const read = f => JSON.parse((String(f).endsWith('.gz')?gunzipSync(fs.readFileSync(f)).toString('utf8'):fs.readFileSync(f,'utf8')).replace(/^\uFEFF/,''));
export function atomic(f, data) {
  fs.mkdirSync(path.dirname(f),{recursive:true});
  const tmp = f + '.' + crypto.randomUUID() + '.tmp';
  const fd = fs.openSync(tmp,'wx');
  try {fs.writeFileSync(fd, JSON.stringify(data,null,2)); fs.fsyncSync(fd);} finally {fs.closeSync(fd);}
  fs.renameSync(tmp,f);
}
export function immutable(dir, data) {
  return publishBytes(dir,Buffer.from(JSON.stringify(data,null,2)),'.json');
}
export function immutableGzip(dir,data){
  return publishBytes(dir,gzipSync(Buffer.from(JSON.stringify(data,null,2))),'.json.gz');
}
function publishBytes(dir,bytes,extension){
  fs.mkdirSync(dir,{recursive:true});
  const hash = crypto.createHash('sha256').update(bytes).digest('hex');
  const f = path.join(dir,hash+extension);
  // Atomic publication; never expose a partly written raw observation.
  if (!fs.existsSync(f)) {
    const tmp=f+'.'+crypto.randomUUID()+'.tmp';
    const fd=fs.openSync(tmp,'wx');
    try {fs.writeFileSync(fd,bytes);fs.fsyncSync(fd);} finally {fs.closeSync(fd);}
    try {fs.linkSync(tmp,f);} catch(e) {if(e.code!=='EEXIST') throw e;} finally {fs.unlinkSync(tmp);}
  }
  if(!fs.readFileSync(f).equals(bytes)) throw Error('Raw hash collision/corruption');
  return f;
}
export function recover(state, rawDir) {
  for(const f of fs.existsSync(rawDir)?fs.readdirSync(rawDir).filter(x=>x.endsWith('.json')):[]) {
    if(crypto.createHash('sha256').update(fs.readFileSync(path.join(rawDir,f))).digest('hex')+'.json'!==f) throw Error('Raw integrity failure: '+f);
    const raw=read(path.join(rawDir,f));
    if(raw.kind!=='detail') continue;
    if(jobId(raw.url)!==jobId(raw.job_id)||!raw.main_text.includes(raw.title)||!raw.main_text.includes('Summary')||!raw.main_text.includes('About the client')) throw Error('Invalid captured detail');
    const item=state.items.find(x=>x.job_id===raw.job_id);
    if(item) {item.status='captured';item.raw_file=path.join('raw',f);}
  }
  for(const item of state.items) if(item.status==='captured'&&(!item.raw_file||!fs.existsSync(path.resolve(rawDir,'..',item.raw_file)))) throw Error('Captured raw file missing');
  for(const item of state.items) if(item.status==='in_progress') item.status=item.attempts>=state.max_attempts?'exhausted':'pending';
  return state;
}
const sleep = ms => new Promise(r=>setTimeout(r,ms));
export function hubRoute(file, now=Date.now()) {
  const stateRoot=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../data/upwork');
  const resolved=path.resolve(file||'');
  const relative=path.relative(stateRoot,resolved);
  if(!file||!relative||relative.startsWith('..')||path.isAbsolute(relative))throw Error('Hub route file must be inside Upwork state');
  let route;
  try {route=read(resolved);} catch {throw Error('Invalid Hub route file');}
  const proxy=route?.proxy;
  let server;
  try {server=new URL(proxy?.server);} catch {throw Error('Invalid Hub loopback proxy');}
  if(server.protocol!=='http:'||!['127.0.0.1','localhost','[::1]'].includes(server.hostname)||!server.port||server.username||server.password||server.search||server.hash||!['','/'].includes(server.pathname))throw Error('Invalid Hub loopback proxy');
  if(typeof proxy.username!=='string'||!proxy.username||typeof proxy.password!=='string'||!proxy.password)throw Error('Hub lease proxy credentials missing');
  if(typeof route.expires_at!=='number'||!Number.isFinite(route.expires_at)||route.expires_at*1000<=now+45000)throw Error('Hub lease expired or too short');
  return {proxy:{server:server.origin,username:proxy.username,password:proxy.password},expires_at:route.expires_at};
}
export async function launchHubBrowser(file, runtime) {
  const route=hubRoute(file);
  const checkLease=()=>{
    if(Date.now()+45000>=route.expires_at*1000)throw Error('Hub lease expired or too short');
  };
  let browser;
  try {
    const req=createRequire(runtime||import.meta.url);
    browser=await req('playwright').chromium.launch({channel:'chrome',headless:true,proxy:route.proxy,
      args:['--disable-quic','--force-webrtc-ip-handling-policy=disable_non_proxied_udp']});
    const context=await browser.newContext({serviceWorkers:'block'});
    await context.route('**/*',async request=>{
      try {checkLease();await request.continue();} catch {await request.abort().catch(()=>{});}
    });
    const page=await context.newPage();
    return {page,checkLease,close:()=>browser.close()};
  } catch {
    if(browser)await browser.close().catch(()=>{});
    // Playwright launch diagnostics can include proxy configuration.
    throw Error('Unable to launch isolated Upwork browser through Hub');
  }
}
function args(argv) {
  const o={}; for(let i=0;i<argv.length;i+=2) {if(!argv[i].startsWith('--')||!argv[i+1]) throw Error('Expected --option value'); o[argv[i].slice(2)]=argv[i+1];} return o;
}
async function main() {
  const a=args(process.argv.slice(2));
  const dir=path.resolve(a.run||'../data/upwork/runs/cli-current');
  const limit=Number(a.limit||5), interval=Number(a.interval||15000);
  if(!Number.isInteger(limit)||limit<1||limit>10||!Number.isFinite(interval)||interval<12000) throw Error('limit 1..10; interval >=12000 ms');
  fs.mkdirSync(dir,{recursive:true});
  const lock=path.join(dir,'collector.lock');
  // Stale lock is removable only after confirming the recorded local PID no longer exists.
  if(fs.existsSync(lock)) {
    const old=read(lock); let alive=true;
    try {process.kill(old.pid,0);} catch(e) {if(e.code==='ESRCH') alive=false; else throw e;}
    if(alive) throw Error('Collector lock held by PID '+old.pid);
    fs.unlinkSync(lock);
  }
  fs.writeFileSync(lock,JSON.stringify({pid:process.pid}),{flag:'wx'});
  let page,session;
  try {
    const stateFile=path.join(dir,'queue.json'), rawDir=path.join(dir,'raw');
    const exists=fs.existsSync(stateFile);
    let state=exists?recover(read(stateFile),rawDir):{schema_version:2,started_at:new Date().toISOString(),query:a.query||'video editing',sort:'recency',limit,min_navigation_interval_ms:interval,max_attempts:2,items:[],discovery_complete:false};
    // Migration of the first prototype's failed discovery (already consumed one request).
    if(exists&&!state.discovery_complete&&state.last_navigation_ms&&state.discovery_attempts===undefined)state.discovery_attempts=1;
    if(state.blocked && a['resume-blocked']!=='true') throw Error('Blocked: inspect state; resume explicitly after access is restored');
    state.blocked=null;
    const save=()=>atomic(stateFile,state);
    save();
    session=await launchHubBrowser(a['route-file'],a.runtime);
    page=session.page;
    async function navigate(url) {
      const u=new URL(url); if(u.hostname!=='www.upwork.com'||u.protocol!=='https:') throw Error('Invalid Upwork URL');
      await sleep(Math.max(0,Math.max(interval,state.min_navigation_interval_ms)-(Date.now()-(state.last_navigation_ms||0))));
      session.checkLease();
      state.last_navigation_ms=Date.now(); save();
      const event={kind:'navigation_start',started_at:new Date(state.last_navigation_ms).toISOString(),url};
      fs.appendFileSync(path.join(dir,'navigation.jsonl'),JSON.stringify(event)+'\n');
      const response=await page.goto(url,{waitUntil:'domcontentloaded',timeout:45000});
      const title=await page.title();
      fs.appendFileSync(path.join(dir,'navigation.jsonl'),JSON.stringify({kind:'navigation_response',observed_at:new Date().toISOString(),url:page.url(),http_status:response?.status()??null,title})+'\n');
      if([401,403,429].includes(response?.status()) || /challenge|just a moment|access denied|verify.*human|трохи зачекайте|подождите/i.test(title)||/\/ab\/account-security\/login|\/login/.test(page.url())) throw Object.assign(Error('Access blocked: '+title),{blocked:true});
    }
    try {
      if(!state.discovery_complete) {
        state.discovery_attempts ||= 0;
        if(state.discovery_attempts>=state.max_attempts)throw Error('Discovery attempt budget exhausted; inspect before starting a new run');
        state.discovery_attempts++;save();
        state.search_url='https://www.upwork.com/nx/search/jobs/?q='+encodeURIComponent(state.query)+'&sort=recency&page=1';
        await navigate(state.search_url);
        await page.waitForFunction(()=>{const cards=[...document.querySelectorAll('article[data-test="JobTile"]')]; return cards.length>0&&cards.every(c=>/\/jobs\/.*~0\d+/.test(c.querySelector('h2 a')?.getAttribute('href')||''));},{},{timeout:25000});
        const cards=await page.locator('article[data-test="JobTile"]').evaluateAll(nodes=>nodes.map(c=>({job_uid:c.getAttribute('data-ev-job-uid'),title:c.querySelector('h2 a').innerText,url:c.querySelector('h2 a').href,position:c.getAttribute('data-ev-position'),page:c.getAttribute('data-ev-page_number'),raw_text:c.innerText,description:c.querySelector('[data-test~="JobDescription"]')?.innerText||null})));
        const raw={schema_version:2,kind:'search',method:'hub_anonymous_playwright_dom',observed_at:new Date().toISOString(),url:page.url(),cards};
        state.search_raw_file=path.relative(dir,immutable(rawDir,raw));
        const known=new Set(a.known?read(a.known).map(jobId):[]);
        state.discovered=cards.length;state.skipped_known=0;
        for(const c of cards) {
          const id=jobId(c.url); if(known.has(id)){state.skipped_known++;continue;}
          if(state.items.length>=state.limit||state.items.some(x=>x.job_id===id))continue;
          state.items.push({...c,job_id:id,card_observed_at:raw.observed_at,status:'pending',attempts:0});
        }
        state.discovery_complete=true;save();
      }
      let capturedThisProcess=0;
      for(const item of state.items) {
        if(item.status==='captured'||item.attempts>=state.max_attempts)continue;
        // Persist attempt before navigation, so termination cannot reset retry budget.
        item.status='in_progress';item.attempts++;save();
        try {
          await navigate('https://www.upwork.com/jobs/'+item.job_id+'/');
          const main=page.locator('main');
          await main.getByText('Summary',{exact:true}).waitFor({timeout:25000});
          await main.getByText('About the client',{exact:true}).waitFor({timeout:25000});
          await main.getByRole('heading',{name:item.title,exact:true}).first().waitFor({timeout:15000});
          const text=await main.innerText();
          if(jobId(page.url())!==item.job_id)throw Error('Detail identity mismatch');
          const raw={schema_version:2,kind:'detail',method:'hub_anonymous_playwright_dom',job_id:item.job_id,job_uid:item.job_uid,title:item.title,requested_url:item.url,url:page.url(),observed_at:new Date().toISOString(),main_text:text,aria_snapshot:await main.ariaSnapshot(),links:await main.locator('a').evaluateAll(ns=>ns.map(n=>({text:n.innerText,href:n.getAttribute('href')})))};
          const f=immutable(rawDir,raw);
          item.raw_file=path.relative(dir,f);item.observed_at=raw.observed_at;item.status='captured';save();
          capturedThisProcess++;console.log(JSON.stringify({captured:item.job_id,title:item.title}));
          if(a['stop-after']&&capturedThisProcess>=Number(a['stop-after']))break;
        } catch(e) {
          item.status=item.attempts>=state.max_attempts?'exhausted':'pending';
          item.last_error={at:new Date().toISOString(),message:e.message};
          immutable(rawDir,{kind:'error',job_id:item.job_id,...item.last_error});
          // Any unexpected access/selector failure stops this invocation; no blind retry.
          state.blocked={reason:e.message,job_id:item.job_id};save();throw e;
        }
      }
    } catch(e) {
      state.blocked ||= {reason:e.message};
      immutable(rawDir,{kind:'error',stage:state.discovery_complete?'detail':'discovery',observed_at:new Date().toISOString(),url:page.url(),message:e.message});
      save();throw e;
    }
    console.log(JSON.stringify({run:dir,captured:state.items.filter(x=>x.status==='captured').length,total:state.items.length}));
  } finally {
    if(page)await page.close().catch(()=>{}); // Only our newly created tab.
    if(session)await session.close().catch(()=>{});
    fs.unlinkSync(lock);
  }
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url))main().then(()=>process.exit(0),e=>{console.error(e.message);process.exit(1);});
