// The original EOT stays in the document. Decoded faces live only in this
// document's FontFaceSet and are removed on a switch. No global installation.
globalThis.KeyeDeckFonts=(()=>{
  const aliases=new Map(),registered=[];
  let active=null,ready=Promise.resolve([]);
  function clear() {
    if(active) {
      active.cancel.abort();
      active.stop?.();
      active=null;
    }
    for(const face of registered)document.fonts.delete(face);
    registered.length=0;
    aliases.clear();
  }
  const allowedName=/^[\p{L}\p{N} .()+_-]{1,128}$/u;
  async function hasLocal(name) {
    // Do not spend time inflating a large face already available in Windows.
    const equivalent={"微软雅黑":"Microsoft YaHei","黑体":"SimHei","宋体":"SimSun","楷体":"KaiTi","仿宋":"FangSong"};
    for(const value of [name,equivalent[name]]){
      if(!value)continue;
      try{
        await new FontFace("KeyeLocalCheck","local("+JSON.stringify(value)+")").load();
        return true;
      } catch {}
    }
    return false;
  }
  async function original(url,id,signal) {
    if(!/^[a-f0-9]{64}$/.test(id)||typeof url!=="string")throw Error("font id");
    const limit=24*1024*1024;
    const prefix="data:application/octet-stream;base64,";
    let data;
    if(url.startsWith(prefix)){
      if(url.length>limit*4/3+prefix.length+4)throw Error("font size");
      const content=url.slice(prefix.length);
      if(Uint8Array.fromBase64)data=Uint8Array.fromBase64(content);
      else{
        const bytes=atob(content);
        data=new Uint8Array(bytes.length);
        for(let i=0;i<bytes.length;i++)data[i]=bytes.charCodeAt(i);
      }
    }else if(url==="/asset/"+id){
      const response=await fetch(url,{signal,redirect:"error",mode:"same-origin"});
      if(!response.ok || Number(response.headers.get("Content-Length"))>limit)throw Error("font not available");
      data=new Uint8Array(await response.arrayBuffer());
    }else throw Error("font path");
    if(data.byteLength<96 || data.byteLength>limit)throw Error("font limit");
    if(globalThis.crypto?.subtle){
      const bytes=new Uint8Array(await crypto.subtle.digest("SHA-256",data));
      if(Array.from(bytes,v=>v.toString(16).padStart(2,"0")).join("")!==id)throw Error("font digest");
    }
    return data;
  }
  function unpack(session,data) {
    // A module worker receives bytes only. Its program is a fixed part of Keye,
    // never read from a slide or a document's assets.
    const code=__MTX_CODE__ + "\n" + String.raw`
      self.onmessage=event=>{
        try{
          const data=event.data,meta=parseEotMetadata(data);
          if(![0,8,256,264].includes(meta.permissions) || meta.encrypted ||
              ![0,1,4,5].includes(meta.flags) || ((meta.permissions&256)&&(meta.flags&1)) ||
              (meta.rootString||"").replace(/\0/g,"") || meta.badVersion)
            throw Error("unsupported EOT");
          const font=eotToTtf(data,{maxOutputBytes:48*1024*1024});
          if(font.length<12 || font.length>48*1024*1024)throw Error("font size");
          self.postMessage(font,[font.buffer]);
        }catch {self.postMessage(null);}
      };`;
    return new Promise((resolve,reject)=>{
      const url=URL.createObjectURL(new Blob([code],{type:"text/javascript"}));
      let worker,timer,closed=false;
      const finish=result=>{
        if(closed)return;
        closed=true;clearTimeout(timer);worker?.terminate();URL.revokeObjectURL(url);
        session.stop=null;
        if(result)resolve(result);else reject(Error("font fallback"));
      };
      try {
        worker=new Worker(url,{type:"module",name:"Keye font"});
        session.stop=()=>finish(null);
        timer=setTimeout(session.stop,8500);
        worker.onerror=e=>{e.preventDefault();finish(null);};
        worker.onmessage=e=>finish(e.data);
        worker.postMessage(data,[data.buffer]);
      }catch {finish(null);}
    });
  }
  function reflow(){
    if(!globalThis.StudioRichText && typeof StudioRichText==="undefined")return;
    for(const body of document.querySelectorAll(".slide-canvas .rt-body.rt-presentation")){
      if(!body.closest(".rt-editing"))StudioRichText.fit(body);
    }
  }
  async function load(session,faces,url) {
    const results=[],local=new Map();
    let budget=120*1024*1024;
    for(const ref of faces){
      if(session!==active)break;
      const state={family:ref.family,bold:ref.bold,italic:ref.italic,status:"fallback"};
      results.push(state);
      try{
        if(!local.has(ref.family))local.set(ref.family,await hasLocal(ref.family));
        if(local.get(ref.family)){state.status="local";continue;}
        if(session!==active||budget<=0)break;
        const data=await original(url(ref.asset),ref.asset,session.cancel.signal);
        if(session!==active)break;
        const font=await unpack(session,data);
        if(session!==active)break;
        if(font.length>budget)continue;
        const face=new FontFace(aliases.get(ref.family),font,{
          display:"swap",weight:ref.bold?"700":"400",style:ref.italic?"italic":"normal"});
        await face.load();
        if(session!==active)break;
        document.fonts.add(face);
        registered.push(face);
        budget-=font.length;state.status="embedded";
        reflow();
      }catch{ /* Original name, system and bundled fallbacks remain available. */ }
    }
    return results;
  }
  function activate(deck,url) {
    clear();
    if(!Array.isArray(deck.pptFonts) || !deck.pptFonts.length || typeof FontFace==="undefined")
      return ready=Promise.resolve([]);
    const faces=deck.pptFonts.slice(0,24).filter(r=>typeof r?.family==="string" && allowedName.test(r.family)
      && /^[a-f0-9]{64}$/.test(r.asset));
    for(const ref of faces)if(!aliases.has(ref.family))aliases.set(ref.family,"KeyeFace"+ref.asset.slice(0,24));
    active={cancel:new AbortController(),stop:null};
    ready=load(active,faces,url);
    return ready;
  }
  return {activate,clear,get ready(){return ready;},prefix:family=>aliases.has(family)?'"'+aliases.get(family)+'",':""};
})();
