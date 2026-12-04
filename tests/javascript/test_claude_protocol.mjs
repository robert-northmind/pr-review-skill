import assert from 'node:assert/strict';
import {buildOptions,publicEvents} from '../../scripts/claude-runtime/protocol.mjs';
const request={mode:'review',cwd:'/tmp/review',binary:'/usr/local/bin/claude',model:'claude-opus-5-5',effort:'high',instructions:'review',session_id:'existing'};
const review=buildOptions(request);
assert.equal(review.pathToClaudeCodeExecutable,request.binary);
assert.equal(review.resume,'existing');assert.equal(review.effort,'high');
assert.equal(review.permissionMode,'auto');assert.equal(review.allowDangerouslySkipPermissions,undefined);
assert.deepEqual(review.settingSources,['user','project','local']);
assert.equal(review.env.HOME,process.env.HOME);
const chat=buildOptions({...request,mode:'chat',effort:''});
assert.equal(chat.effort,undefined);assert.equal(chat.permissionMode,'dontAsk');
assert.equal(chat.tools.includes('Bash'),false);assert.equal(chat.tools.includes('Read'),true);
assert.deepEqual(chat.settingSources,[]);assert.equal(chat.settings.disableAllHooks,true);
// Chat may read only its checkout plus explicitly named review files, never the whole disk.
assert.equal(chat.allowedTools.includes('Read'),false);
const scoped=buildOptions({...request,mode:'chat',context:{readable:['/runs/r1/','/claude/t.jsonl','relative/x','/bad/../x','/a(b)/','/star/*']}});
assert.deepEqual(scoped.allowedTools.filter(r=>/^(Read|Grep|Glob)\(/.test(r)),
  ['Read(//runs/r1/**)','Grep(//runs/r1/**)','Glob(//runs/r1/**)','Read(//claude/t.jsonl)','Grep(//claude/t.jsonl)','Glob(//claude/t.jsonl)']);
// Offline chats (finding checks before posting) cannot search or fetch the web.
assert.ok(chat.tools.includes('WebSearch'));
const offline=buildOptions({...request,mode:'chat',context:{offline:true}});
for(const name of ['WebSearch','WebFetch']){assert.equal(offline.tools.includes(name),false);assert.equal(offline.allowedTools.includes(name),false);assert.ok(offline.disallowedTools.includes(name));}
const events=publicEvents({type:'assistant',message:{content:[{type:'thinking',thinking:'secret'},{type:'tool_use',name:'Read',input:{file_path:'secret-path'}},{type:'text',text:'Public update'}]}});
assert.ok(events.some(e=>e.type==='update'&&e.text==='Public update'));assert.ok(!JSON.stringify(events).includes('secret'));
assert.deepEqual(publicEvents({type:'stream_event',parent_tool_use_id:'subagent',event:{type:'content_block_delta',index:0,delta:{type:'text_delta',text:'not parent answer'}}}),[]);
assert.equal(publicEvents({type:'result',subtype:'error_max_turns',is_error:true,errors:['private'],result:''})[0].completed,false);
const [result]=publicEvents({type:'result',subtype:'success',is_error:false,result:'done',total_cost_usd:8.5,
  modelUsage:{'claude-opus-5-5':{inputTokens:1,outputTokens:2,cacheReadInputTokens:3,cacheCreationInputTokens:4,costUSD:8.5,costBasis:'list',canonicalModel:'secret'}}});
assert.deepEqual(result.cost,{total_cost_usd:8.5,modelUsage:{'claude-opus-5-5':{inputTokens:1,outputTokens:2,cacheReadInputTokens:3,cacheCreationInputTokens:4,costUSD:8.5,costBasis:'list'}}});
assert.equal(publicEvents({type:'result',subtype:'success',is_error:false,result:''})[0].cost,null);
console.log('Claude protocol: settings isolation, session resume, permissions, event redaction, subagent filtering and cost totals passed.');
