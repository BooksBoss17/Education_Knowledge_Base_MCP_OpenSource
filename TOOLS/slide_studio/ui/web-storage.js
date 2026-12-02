"use strict";
// Only the installed/local editor and presenter load this adapter. Portable
// files contain neither the grant nor the local cache.
const StudioWebStorage = (() => {
  function install(url, initial) {
    let revision=initial.revision;
    let conflicted=false;
    const entries=new Map(initial.items);
    const request=(command)=>{
      const xhr=new XMLHttpRequest();
      xhr.open("POST",url,false);
      xhr.setRequestHeader("Content-Type","text/plain;charset=UTF-8");
      xhr.send(JSON.stringify(command));
      if(xhr.status!==200)throw new DOMException("可页本机缓存未写入","InvalidStateError");
      return JSON.parse(xhr.responseText);
    };
    function reload() {parent.postMessage({type:"keye-cache-reload"},"*");}
    function commit(command) {
      const answer=request({...command,revision});
      if(answer.quota)throw new DOMException("网页本机缓存空间不足","QuotaExceededError");
      if(answer.conflict){
        if(!conflicted){
          conflicted=true;
          const box=document.createElement("aside"),button=document.createElement("button");
          box.setAttribute("role","alert");
          box.style.cssText="position:fixed;bottom:1em;left:1em;z-index:2147483647;background:white;color:#202828;padding:.7em;border:1px solid #b4914e";
          box.append("另一窗口已更新本页，本次输入尚未保存。 ");
          button.type="button";button.textContent="读取最新记录";button.onclick=reload;
          box.append(button);(document.body||document.documentElement).append(box);
        }
        throw new DOMException("另一窗口已更新此页","InvalidStateError");
      }
      revision=answer.revision;
      parent.postMessage({type:"keye-cache-changed"},"*");
    }
    function setItem(key,value) {
      key=String(key);value=String(value);
      if(entries.get(key)===value)return;
      commit({op:"set",key,value});
      entries.set(key,value);
    }
    function removeItem(key) {
      key=String(key);
      if(!entries.has(key))return;
      commit({op:"remove",key});
      entries.delete(key);
    }
    const api=Object.create(null);
    Object.defineProperties(api,{
      getItem:{value:key=>entries.get(String(key))??null},
      setItem:{value:setItem},removeItem:{value:removeItem},
      clear:{value:()=>{if(entries.size){commit({op:"clear"});entries.clear();}}},
      key:{value:index=>Array.from(entries.keys())[Number(index)>>>0]??null},
      length:{get:()=>entries.size}
    });
    const storage=new Proxy(api,{
      get:(obj,key)=>Reflect.has(obj,key)?Reflect.get(obj,key):entries.get(key),
      has:(obj,key)=>Reflect.has(obj,key)||entries.has(key),
      set:(obj,key,value)=>{if(typeof key!=="string" || Reflect.has(obj,key))return false;setItem(key,value);return true;},
      deleteProperty:(obj,key)=>{if(Reflect.has(obj,key))return false;removeItem(key);return true;},
      ownKeys:obj=>[...Reflect.ownKeys(obj),...Array.from(entries.keys()).filter(k=>!Reflect.has(obj,k))],
      getOwnPropertyDescriptor:(obj,key)=>Reflect.getOwnPropertyDescriptor(obj,key)||
        (entries.has(key)?{configurable:true,enumerable:true,writable:true,value:entries.get(key)}:undefined)
    });
    Object.defineProperty(window,"localStorage",{value:storage});
    addEventListener("message",e=>{
      if(!conflicted && e.source===parent && e.data?.type==="keye-cache-check" && request({op:"version"}).revision!==revision)reload();
    });
  }
  const reloaders=new WeakMap();
  const updates=new BroadcastChannel("keye-local-web-storage");
  const pending=new Set();
  let timer;
  function changed(scope){
    pending.add(scope);
    clearTimeout(timer);
    timer=setTimeout(()=>{
      for(const frame of document.querySelectorAll("iframe.web-page-frame")){
        if(pending.has(frame.dataset.cacheScope))frame.contentWindow?.postMessage({type:"keye-cache-check"},"*");
      }
      pending.clear();
    },100);
  }
  updates.onmessage=e=>{if(typeof e.data==="string")changed(e.data);};
  async function prepare(frame,scope,reload) {
    const response=await fetch("/api/web-cache/open",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(scope)});
    if(!response.ok)throw Error("本机缓存不可用");
    const {path,revision,items}=await response.json();
    const url=new URL(path,location.origin).href;
    const seed=JSON.stringify({revision,items:Object.entries(items)}).replaceAll("<","\\u003c");
    reloaders.set(frame,reload);
    return {url,script:"<script>("+install.toString()+")("+JSON.stringify(url)+","+seed+");<\/script>"};
  }
  function check(){
    for(const frame of document.querySelectorAll("iframe.web-page-frame")){
      if(reloaders.has(frame))frame.contentWindow?.postMessage({type:"keye-cache-check"},"*");
    }
  }
  addEventListener("focus",check);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)check();});
  addEventListener("message",event=>{
    const type=event.data?.type;
    if(event.origin!=="null" || (type!=="keye-cache-reload" && type!=="keye-cache-changed"))return;
    for(const frame of document.querySelectorAll("iframe.web-page-frame")){
      if(frame.contentWindow!==event.source || !reloaders.has(frame))continue;
      if(type==="keye-cache-reload")reloaders.get(frame)();
      else{
        changed(frame.dataset.cacheScope);
        updates.postMessage(frame.dataset.cacheScope);
      }
      break;
    }
  });
  return {prepare,check};
})();
