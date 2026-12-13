// Scripts are data in the enclosing document. Only the isolated component runs them.
const StudioLibraries = (() => {
  const caches = new WeakMap();
  const prefix = 'data:application/octet-stream;base64,';
  async function load(getAsset, digest) {
    const url = getAsset(digest);
    let bytes;
    if (typeof url === "string" && url.startsWith(prefix)) {
      const raw = atob(url.slice(prefix.length));
      bytes = new Uint8Array(raw.length);
      for (let i=0;i<raw.length;i++) bytes[i] = raw.charCodeAt(i);
    } else if (url === "/asset/"+digest && location.protocol !== "file:") {
      const res = await fetch(url,{mode:"same-origin",redirect:"error"});
      if (!res.ok) throw Error("素材读取失败");
      bytes = new Uint8Array(await res.arrayBuffer());
    } else throw Error("没有内嵌资源");
    const actual = new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
    if (Array.from(actual,v=>v.toString(16).padStart(2,"0")).join("") !== digest)
      throw Error("资源校验失败");
    if (bytes.length < 18 || bytes[0]!==31 || bytes[1]!==139)
      throw Error("离线资源压缩格式无效");
    const size=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength).getUint32(bytes.length-4,true);
    if(!size || size>4194304)throw Error("离线资源大小无效");
    const text=KeyeInflate.decode(bytes,{out:new Uint8Array(size)});
    if(text.length!==size)throw Error("离线资源不完整");
    const js = new TextDecoder("utf-8",{fatal:true}).decode(text);
    return "<script>"+js.replace(/<\/script/gi,"<\\/script")+"\n<\/script>";
  }
  function scripts(dependencies, getAsset) {
    if(!Array.isArray(dependencies) || dependencies.length>32 || typeof getAsset!=="function")
      return Promise.reject(Error("资源清单无效"));
    let cache=caches.get(getAsset);
    if (!cache) caches.set(getAsset,cache=new Map());
    return Promise.all(dependencies.map(async ref=>{
      const hash=ref?.asset;
      if (typeof hash!=="string" || !/^[0-9a-f]{64}$/.test(hash)) throw Error("无效资源标识");
      if (!cache.has(hash)) cache.set(hash,load(getAsset,hash).catch(error=>{
        cache.delete(hash);
        throw error;
      }));
      return cache.get(hash);
    })).then(parts=>parts.join(""));
  }
  return {scripts};
})();
