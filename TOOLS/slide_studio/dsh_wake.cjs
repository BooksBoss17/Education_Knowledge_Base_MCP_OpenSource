"use strict";
// Local DSH Cordis plugin. The host supplies the actual calling session identity.
const { DatabaseSync } = require("node:sqlite");
const { createHash,randomUUID } = require("node:crypto");
const { existsSync } = require("node:fs");
const { isAbsolute } = require("node:path");
exports.name = "keye-session-delivery";
exports.inject = ["tools", "sessionController"];

exports.apply = function (ctx, config) {
  if (!isAbsolute(config.database) || !/^[a-f0-9]{32}$/.test(config.route)) throw Error("Invalid Keye delivery configuration");
  const route = "dsh:" + config.route;
  const stop = new AbortController();
  let db, working = false;
  function library() {
    if (!db) {
      if (!existsSync(config.database)) throw Error("请先打开可页");
      db = new DatabaseSync(config.database);
      db.exec("PRAGMA busy_timeout=1000");
    }
    return db;
  }
  ctx.tools.register({
    name:"keye_enable_delivery",
    description:"Use the credential returned to this chat by studio_session_pair to enable its Keye notifications. Never display the credential. Then finish the turn.",
    parameters:{type:"object",properties:{credential:{type:"string"}},required:["credential"],additionalProperties:false},
    output:{schema:{type:"string"},render:(_args,value)=>[{type:"text",text:value}]},
    async execute({credential}, exec) {
      const thread = exec.agent?.id;
      if (!thread || typeof credential!=="string" || credential.length<24 || credential.length>128) throw Error("需要本聊天的绑定凭据");
      const hash = createHash("sha256").update(credential).digest("hex");
      const result = library().prepare(`UPDATE session_links SET thread=?,wake_endpoint=?,version=version+1
        WHERE token_hash=? AND host='DSH' AND state='bound'
          AND (wake_endpoint='' OR (wake_endpoint=? AND thread=?))`)
        .run(thread,route,hash,route,thread);
      if (result.changes!==1) throw Error("请先在当前聊天完成可页配对，或重新生成配对码");
      return "已为当前 DSH 会话启用可页消息。结束本轮，收到通知后再取件。";
    }
  });

  // The controller's cancel operation is scoped to a session. Inspect the
  // calling agent's committed turn synchronously with cancel so an unrelated
  // turn or a second user input can never be interrupted by a stale request.
  function identify(agent,task) {
    if(!agent || typeof agent.session?.snapshotEvents!=="function")return "mismatch";
    const events=agent.session.snapshotEvents();
    const key="keye-"+task;
    const index=events.findLastIndex(e=>e.type==="user/message" && e.data?.source?.kind==="user"
                                            && e.data?.source?.rpcId===key);
    if(index<0)return "mismatch";
    const first=events.slice(0,index).findLastIndex(e=>e.type==="turn/start");
    if(first<0)return "mismatch";
    const turn=events.slice(first+1);
    const end=turn.find(e=>e.type==="turn/end" || e.type==="turn/start");
    if(end?.type==="turn/end" && end.seq>events[index].seq)
      return end.data?.reason?.kind==="aborted" ? "interrupted" : "ended";
    if(end || turn.filter(e=>e.type==="user/message" && e.data?.source?.kind==="user").length!==1)
      return "mismatch";
    const status=typeof agent.status==="function" ? agent.status() : agent.status;
    return status==="running" ? "running" : "uncertain";
  }

  let stopping=false;
  async function interrupt() {
    if(stopping || stop.signal.aborted || !existsSync(config.database))return;
    stopping=true;
    let job;
    const lease=randomUUID();
    try {
      const conn=library(), now=Date.now()/1000;
      job=conn.prepare(`SELECT s.task,s.link,l.thread,t.thread AS origin,t.endpoint,t.turn
        FROM client_stops s JOIN session_links l ON l.id=s.link
        JOIN session_messages m ON m.link=s.link AND m.id=s.task
        LEFT JOIN client_turns t ON t.task=s.task AND t.link=s.link
        WHERE l.state='bound' AND l.host='DSH' AND l.wake_endpoint=? AND s.phase='requested'
        AND s.deadline>? AND m.wake!='dispatching' AND NOT (s.reason='sending' AND m.wake IN ('busy','unavailable'))
        ORDER BY s.updated LIMIT 1`).get(route,now);
      if(!job)return;
      const claimed=conn.prepare(`UPDATE client_stops SET phase='running',lease=?,deadline=?
              WHERE task=? AND phase='requested'`).run(lease,now+12,job.task);
      if(!claimed.changes)return;
      let result="mismatch";
      if(job.thread && job.thread===job.origin && job.endpoint===route && job.turn==="keye-"+job.task) {
        const sessionId=job.thread;
        const {agent}=await ctx.sessionController.resolveAgent(sessionId);
        const state=await ctx.sessionController.state({sessionId},stop.signal);
        if(stop.signal.aborted)return;
        const current=conn.prepare(`SELECT 1 FROM client_stops s JOIN session_links l ON l.id=s.link
          WHERE s.phase='running' AND s.task=? AND s.lease=? AND s.deadline>?
          AND l.state='bound' AND l.thread=? AND l.wake_endpoint=?`);
        if(!current.get(job.task,lease,Date.now()/1000,sessionId,route))return;
        result=identify(agent,job.task);
        if(result==="running") {
          if(!state.running || state.queue?.length)result="mismatch";
          else {
            const receipt=await ctx.sessionController.cancel({sessionId});
            result="uncertain";
            if(receipt?.accepted) {
              for(let n=0;n<40 && !stop.signal.aborted;n++) {
                const status=identify(agent,job.task);
                if(status==="ended" || status==="interrupted"){result=status;break;}
                await new Promise(resolve=>setTimeout(resolve,120));
              }
            }
          }
        }
      }
      if(stop.signal.aborted)return;
      const phase=["ended","interrupted"].includes(result)?"receipt":"manual";
      conn.prepare(`UPDATE client_stops SET phase=?,reason=?,updated=?,lease=''
          WHERE task=? AND phase='running' AND lease=?`).run(phase,result,Date.now()/1000,job.task,lease);
    } catch { /* The editor recovers an expired lease without assuming success. */ }
    finally {stopping=false;}
  }

  async function deliver() {
    if (working || stop.signal.aborted || !existsSync(config.database)) return;
    working=true;
    try {
      const conn=library(), now=Date.now()/1000;
      const item=conn.prepare(`SELECT m.id,m.link,l.thread FROM session_messages m JOIN session_links l ON l.id=m.link
        WHERE l.state='bound' AND l.host='DSH' AND l.wake_endpoint=? AND m.state='queued' AND m.retry_at<=?
          AND m.wake IN ('ready','busy')
          AND NOT EXISTS (SELECT 1 FROM client_stops s WHERE s.link=m.link AND s.phase IN ('requested','running','receipt','manual'))
          AND NOT EXISTS
          (SELECT 1 FROM session_messages p WHERE p.link=m.link AND p.rowid<m.rowid AND p.state IN ('queued','offered','received'))
        ORDER BY m.rowid LIMIT 1`).get(route,now);
      if (!item) return;
      const state=await ctx.sessionController.state({sessionId:item.thread},stop.signal);
      if(stop.signal.aborted)return;
      if(state.running || state.queue?.length || state.pendingInput?.length) {
        conn.prepare("UPDATE session_messages SET wake='busy',retry_at=? WHERE id=? AND state='queued' AND wake IN ('ready','busy') AND retry_at<=?")
            .run(now+2,item.id,now);
        return;
      }
      const requestId="keye-"+item.id;
      conn.exec("BEGIN IMMEDIATE");
      try {
        const claimed=conn.prepare(`UPDATE session_messages SET wake='dispatching',retry_at=?
            WHERE id=? AND state='queued' AND wake IN ('ready','busy') AND retry_at<=?
            AND NOT EXISTS(SELECT 1 FROM client_stops s WHERE s.link=session_messages.link AND s.phase IN ('requested','running','receipt','manual'))
            AND EXISTS(SELECT 1 FROM session_links
            WHERE id=session_messages.link AND id=? AND state='bound' AND host='DSH' AND wake_endpoint=? AND thread=?)`)
            .run(now+30,item.id,now,item.link,route,item.thread);
        if(!claimed.changes){conn.exec("ROLLBACK");return;}
        conn.prepare(`INSERT OR REPLACE INTO client_turns(task,link,thread,endpoint,turn,started)
           VALUES(?,?,?,?,?,?)`).run(item.id,item.link,item.thread,route,requestId,now);
        conn.exec("COMMIT");
      } catch (e) {conn.exec("ROLLBACK");throw e;}
      let outcome="sent";
      try {
        const receipt=await ctx.sessionController.prompt({sessionId:item.thread,requestId,mode:"queue",
          content:[{type:"text",text:"可页有新留言（"+item.id+"）。用本聊天绑定凭据调用 studio_session_receive（timeout 0），确认后处理并用 studio_session_reply 回写，在原聊天展示本条完整答复再结束回合。若已打断，立即结束本轮。"}]},stop.signal);
        // Missing acknowledgement may follow an accepted prompt. Only an explicit
        // refusal is safe to retry, with exactly the same request id.
        if (receipt?.accepted!==true) outcome=receipt?.accepted===false ? "busy" : "uncertain";
      } catch { outcome="uncertain"; }
      if (!stop.signal.aborted) {
        conn.prepare("UPDATE session_messages SET wake=?,retry_at=? WHERE id=? AND wake='dispatching'").run(outcome,now+15,item.id);
        conn.prepare("UPDATE session_links SET version=version+1 WHERE id=?").run(item.link);
      }
    } catch { /* The slide library can be absent, upgrading, or busy. Retry locally. */ }
    finally { working=false; }
  }
  ctx.effect(()=>{
    const timer=setInterval(deliver,850);
    const control=setInterval(interrupt,250);
    return ()=>{stop.abort();clearInterval(timer);clearInterval(control);if(db)db.close();};
  });
};
