import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {hubRoute} from '../../upwork/collect.mjs';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../../data/upwork');
const state=path.join(root,'tests');fs.mkdirSync(state,{recursive:true});

test('Hub route requires a project-owned file and a current lease',()=>{
  const directory=fs.mkdtempSync(path.join(state,'route-'));
  const file=path.join(directory,'route.json');const now=Date.now();
  const route={proxy:{server:'http://127.0.0.1:18888',username:'test-session',password:'test-password'},expires_at:now/1000+120};
  try {
    fs.writeFileSync(file,JSON.stringify(route));
    assert.equal(hubRoute(file,now).proxy.server,route.proxy.server);
    assert.throws(()=>hubRoute(path.join(path.dirname(root),'outside.json'),now),/inside Upwork state/);
    assert.throws(()=>hubRoute(file,now+100000),/expired or too short/);
  } finally {fs.rmSync(directory,{recursive:true,force:true});}
});

test('Hub route rejects remote endpoints and embedded credentials',()=>{
  const directory=fs.mkdtempSync(path.join(state,'route-'));const file=path.join(directory,'route.json');
  try {
    for(const server of ['http://example.com:18888','http://user:secret@127.0.0.1:18888','http://127.0.0.1:18888/?secret=x']) {
      fs.writeFileSync(file,JSON.stringify({proxy:{server,username:'test',password:'test'},expires_at:Date.now()/1000+120}));
      assert.throws(()=>hubRoute(file),/Invalid Hub loopback proxy/);
    }
  } finally {fs.rmSync(directory,{recursive:true,force:true});}
});
