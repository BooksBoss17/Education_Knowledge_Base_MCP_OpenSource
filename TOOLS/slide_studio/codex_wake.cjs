"use strict";
// Only connect to an already-running shared server. Never resume a second copy or guess a thread.
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {createHash} = require("node:crypto");
const fs = require("node:fs");
const input = JSON.parse(fs.readFileSync(0, "utf8").replace(/^\uFEFF/,""));
let transport, end, seq = 0, submitted = false;
const pending = new Map();
let startedTurn = null, completed = null;
function reminder(task) {
  return "来自可页的留言（"+task+"）。用原凭据调用 studio_session_receive（timeout=0）领取，确认后按用户要求处理。回写可页后在本聊天显示问题与完整答复，保留分段和公式，不要只报完成。已打断则停止。";
}
function previousReminder(task) {
  return "可页有新留言（"+task+"）。请用本聊天已有的凭据调用 studio_session_receive，确认并处理，回复后结束本轮。若已打断，立即结束本轮。";
}
function message(line) {
  let m;
  try { m=JSON.parse(line); } catch { return; }
  if (m.method==="turn/completed" && m.params?.threadId===input.thread && m.params?.turn?.id===input.turn)
    completed=m.params.turn.status;
  if (!Object.hasOwn(m,"id") || !pending.has(m.id)) return;
  const {resolve,reject} = pending.get(m.id);
  pending.delete(m.id);
  if (m.error) reject(Error("protocol")); else resolve(m.result);
}
function closed() {
  for (const {reject} of pending.values()) reject(Error("transport"));
  pending.clear();
}
async function connect() {
  const url=process.env.CLASSPAGE_CODEX_WS;
  if (url) {
    const u=new URL(url);
    if (u.protocol!=="ws:" || !["127.0.0.1","[::1]"].includes(u.hostname) || u.username || u.password || u.search || u.hash)
      throw Error("仅支持明确配置的本机共享 WebSocket 服务");
    const ws = new WebSocket(u.href);
    end=()=>ws.close();
    ws.addEventListener("message",e=>message(String(e.data)));
    ws.addEventListener("close",closed);
    await new Promise((ok,bad)=>{ws.addEventListener("open",ok,{once:true});ws.addEventListener("error",bad,{once:true})});
    transport=m=>ws.send(JSON.stringify(m));
  } else {
    const args=["app-server","proxy"];
    if(process.env.CLASSPAGE_CODEX_SOCKET)args.push("--sock",process.env.CLASSPAGE_CODEX_SOCKET);
    const p=spawn(input.codex || (process.platform==="win32"?"codex.exe":"codex"),args,{windowsHide:true,stdio:["pipe","pipe","ignore"]});
    end=()=>{p.stdin.end();p.kill()};
    p.on("error",closed);p.on("exit",closed);p.stdin.on("error",closed);
    createInterface({input:p.stdout}).on("line",message);
    transport=m=>p.stdin.write(JSON.stringify(m)+"\n");
  }
}
function rpc(method,params) {
  return new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});transport({id,method,params})});
}
function hasPairingReceipt(turns) {
  for(const turn of turns) for(const item of turn.items || []) {
    if(item.type!=="userMessage")continue;
    for(const block of item.content || []) {
      if(block.type!=="text" || !block.text.includes("studio_session_pair"))continue;
      const codes=block.text.toUpperCase().match(/\bCP-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}\b/g)||[];
      if(codes.some(c=>createHash("sha256").update(c).digest("hex")===input.proof))return true;
    }
  }
  return false;
}
function endStatus(status) {
  if(status==="interrupted")return "interrupted";
  if(status==="completed" || status==="failed")return "ended";
  return "";
}
async function stopTurn() {
  if(!input.turn || typeof input.turn!=="string")return "mismatch";
  const page=()=>rpc("thread/turns/list",{threadId:input.thread,limit:4,sortDirection:"desc",itemsView:"full"});
  const turns=(await page()).data;
  const target=turns.find(t=>t.id===input.turn);
  if(!target)return "mismatch";
  const users=target.items.filter(i=>i.type==="userMessage");
  if(users.length!==1 || users[0].content.length!==1 || ![reminder(input.task),previousReminder(input.task)].includes(users[0].content[0].text))return "mismatch";
  const finished=endStatus(target.status);
  if(finished)return finished;
  if(target.status!=="inProgress" || turns[0].id!==input.turn)return "mismatch";
  // Never fall back to a thread-wide interrupt. An empty RPC response is only
  // acceptance. A matching terminal event or persisted turn status is required.
  submitted=true;
  try { await rpc("turn/interrupt",{threadId:input.thread,turnId:input.turn}); }
  catch { /* A natural completion may have raced the interrupt. */ }
  for(let n=0;n<20;n++) {
    if(endStatus(completed))return endStatus(completed);
    const actual=(await page()).data.find(t=>t.id===input.turn);
    if(endStatus(actual?.status))return endStatus(actual.status);
    await new Promise(resolve=>setTimeout(resolve,170));
  }
  return "uncertain";
}
async function run() {
  if(input.action!=="reload" && !/^[0-9a-f-]{36}$/i.test(input.thread))return "no_thread";
  await connect();
  await rpc("initialize",{clientInfo:{name:"classpage-studio",version:"1.0"},capabilities:{experimentalApi:true}});
  transport({method:"initialized"});
  if(input.action==="reload"){
    await rpc("config/mcpServer/reload",null);
    return "reloaded";
  }
  const r=await rpc("thread/read",{threadId:input.thread,includeTurns:false});
  if(r.thread.id!==input.thread || !["active","idle"].includes(r.thread.status.type))return "not_loaded";
  if(input.action==="verify") {
    const page=await rpc("thread/turns/list",{threadId:input.thread,limit:12,sortDirection:"desc",itemsView:"full"});
    return hasPairingReceipt(page.data)?"verified":"no_proof";
  }
  if(!/^[a-f0-9]{32}$/.test(input.task))return "mismatch";
  if(input.action==="stop")return stopTurn();
  if(input.action!=="notify")throw Error("action");
  if(r.thread.status.type!=="idle")return "busy";
  // An RPC can finish after the pre-submit watchdog already reported a safe retry.
  if(done)return "unavailable";
  submitted=true;
  const reply=await rpc("turn/start",{threadId:input.thread,input:[{type:"text",text:reminder(input.task),text_elements:[]}]});
  startedTurn=reply?.turn?.id;
  if(!startedTurn)return "uncertain";
  return "sent";
}
let done=false;
function finish(status) {
  if(done)return;
  done=true;
  process.stdout.write(JSON.stringify({status,turn:startedTurn})+"\n");
  try {end?.()}catch{}
  setTimeout(()=>process.exit(0),20);
}
const timer=setTimeout(()=>finish(submitted?"uncertain":"unavailable"),6500);
run().then(finish,()=>finish(submitted?"uncertain":"unavailable")).finally(()=>clearTimeout(timer));
