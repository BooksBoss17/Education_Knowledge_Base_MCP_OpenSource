"use strict";
// Local DSH Cordis plugin. The host supplies the actual calling session identity.
const { DatabaseSync } = require("node:sqlite");
const { createHash } = require("node:crypto");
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

  async function deliver() {
    if (working || stop.signal.aborted || !existsSync(config.database)) return;
    working=true;
    try {
      const conn=library(), now=Date.now()/1000;
      const item=conn.prepare(`SELECT m.id,m.link,l.thread FROM session_messages m JOIN session_links l ON l.id=m.link
        WHERE l.state='bound' AND l.wake_endpoint=? AND m.state='queued' AND m.retry_at<=?
          AND m.wake IN ('ready','busy','dispatching') AND NOT EXISTS
          (SELECT 1 FROM session_messages p WHERE p.link=m.link AND p.rowid<m.rowid AND p.state IN ('queued','offered','received'))
        ORDER BY m.rowid LIMIT 1`).get(route,now);
      if (!item) return;
      const claimed=conn.prepare(`UPDATE session_messages SET wake='dispatching',retry_at=? WHERE id=? AND state='queued' AND retry_at<=?
        AND EXISTS(SELECT 1 FROM session_links WHERE id=? AND state='bound' AND wake_endpoint=?)`).run(now+30,item.id,now,item.link,route);
      if (!claimed.changes) return;
      let outcome="sent";
      try {
        const receipt=await ctx.sessionController.prompt({sessionId:item.thread,requestId:"keye-"+item.id,mode:"queue",
          content:[{type:"text",text:"可页有一条新留言。使用本聊天绑定凭据调用 studio_session_receive（timeout 0），确认后处理选中页，用 studio_session_reply 回写修改，然后结束回合。"}]},stop.signal);
        if (!receipt?.accepted) outcome="busy";
      } catch { outcome="busy"; }
      if (!stop.signal.aborted) {
        conn.prepare("UPDATE session_messages SET wake=?,retry_at=? WHERE id=? AND wake='dispatching'").run(outcome,now+15,item.id);
        conn.prepare("UPDATE session_links SET version=version+1 WHERE id=?").run(item.link);
      }
    } catch { /* The slide library can be absent, upgrading, or busy. Retry locally. */ }
    finally { working=false; }
  }
  ctx.effect(()=>{
    const timer=setInterval(deliver,850);
    return ()=>{stop.abort();clearInterval(timer);if(db)db.close();};
  });
};
