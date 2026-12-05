import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {atomic,immutable,recover,read,jobId} from '../../upwork/collect.mjs';

const stateRoot=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../../data/tmp/tests');
fs.mkdirSync(stateRoot,{recursive:true});
function sandbox(fn){const dir=fs.mkdtempSync(path.join(stateRoot,'test-queue-'));try{fn(dir);}finally{assert.equal(path.dirname(path.resolve(dir)),stateRoot);assert.ok(path.basename(dir).startsWith('test-queue-'));fs.rmSync(dir,{recursive:true});}}
test('String IDs retain leading zero and precision',()=>{
  assert.equal(jobId('https://www.upwork.com/jobs/~022103498206230693782/'),'~022103498206230693782');
  assert.throws(()=>jobId(22103498206230693782));
});
test('Interrupted attempts consume bounded budget',()=>sandbox(dir=>{
  const q={max_attempts:2,items:[{job_id:'~022123',status:'in_progress',attempts:1}]};
  atomic(path.join(dir,'queue.json'),q);
  let restored=recover(read(path.join(dir,'queue.json')),path.join(dir,'raw'));
  assert.equal(restored.items[0].status,'pending');
  restored.items[0].status='in_progress';restored.items[0].attempts=2;
  assert.equal(recover(restored,path.join(dir,'raw')).items[0].status,'exhausted');
}));
test('Process exits after raw publish before queue commit: resume captures once',()=>sandbox(dir=>{
  const q={max_attempts:2,items:[{job_id:'~022123',status:'in_progress',attempts:1}]};
  atomic(path.join(dir,'queue.json'),q);
  const raw={kind:'detail',job_id:'~022123',url:'https://www.upwork.com/jobs/~022123/',title:'Test',main_text:'Test\nSummary\nBrief\nAbout the client'};
  const code=`import {immutable} from ${JSON.stringify(new URL('../../upwork/collect.mjs',import.meta.url).href)}; immutable(${JSON.stringify(path.join(dir,'raw'))},${JSON.stringify(raw)}); process.exit(17);`;
  assert.equal(spawnSync(process.execPath,['--input-type=module','-e',code]).status,17);
  const restored=recover(read(path.join(dir,'queue.json')),path.join(dir,'raw'));
  assert.equal(restored.items[0].status,'captured');
  immutable(path.join(dir,'raw'),raw);
  assert.equal(fs.readdirSync(path.join(dir,'raw')).length,1);
  const f=path.join(dir,restored.items[0].raw_file);fs.appendFileSync(f,' ');
  assert.throws(()=>recover(restored,path.join(dir,'raw')),/integrity/);
}));
