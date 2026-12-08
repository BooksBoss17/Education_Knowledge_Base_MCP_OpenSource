function slideWheelDelta(event) {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey)
    return 0;

  const { deltaMode, deltaX, deltaY, target } = event;
  if (Math.abs(deltaY) <= Math.abs(deltaX)) return 0;
  if (target instanceof Element) {
    if (
      target.closest(
        "input, select, textarea, audio, video, [contenteditable], .speaker-notes",
      )
    )
      return 0;
    // Leave the wheel to scrollable content in notes, components and tables.
    for (let node = target; node; node = node.parentElement) {
      if (
        node.scrollHeight > node.clientHeight &&
        /^(auto|scroll|overlay)$/.test(getComputedStyle(node).overflowY)
      )
        return 0;
    }
  }
  return deltaY * (deltaMode === 1 ? 16 : deltaMode === 2 ? innerHeight : 1);
}

function isSlideArrow(event) {
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key) ||
      event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
    return false;
  const target = event.target;
  return !(target instanceof Element && (target.isContentEditable ||
    target.closest('input,textarea,select,audio,video,[role="slider"],[role="spinbutton"],[role="tablist"],[role="listbox"],[role="menu"],[role="radiogroup"]')));
}

/* Interactive content runs in a document with a separate, opaque origin. */
const StudioComponent = (() => {
  // Register after the embedded page has installed its own keyboard handlers.
  const frameArrows = `addEventListener("load", () => {
    const eligible = ${isSlideArrow.toString()};
    addEventListener("keydown", event => {
      if (!eligible(event) || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      parent.postMessage({type:"studio-arrow",key:event.key}, "*");
    });
  }, {once:true});`;
  function officeFormula(xml) {
    const ns = "http://schemas.openxmlformats.org/officeDocument/2006/math";
    const root = new DOMParser().parseFromString(xml, "application/xml").documentElement;
    if (root.namespaceURI !== ns || !["oMath", "oMathPara"].includes(root.localName)) return null;
    const math = (name, ...children) => {
      const node = document.createElementNS("http://www.w3.org/1998/Math/MathML", name);
      node.append(...children);
      return node;
    };
    function convert(node) {
      const name = node.localName;
      const kids = [...node.children].filter(n => n.namespaceURI === ns && !n.localName.endsWith("Pr"));
      const part = key => {
        const child = kids.find(n => n.localName === key);
        return child ? convert(child) : math("mrow");
      };
      const prop = (key, fallback) => node.firstElementChild?.localName === name+"Pr"
        ? node.firstElementChild.getElementsByTagNameNS(ns,key)[0]?.getAttributeNS(ns,"val") ?? fallback : fallback;
      if (name === "t") return math("mtext",node.textContent);
      if (name === "f") return math("mfrac",part("num"),part("den"));
      if (name === "rad") return prop("degHide","0") === "1" || !part("deg").textContent
        ? math("msqrt",part("e")) : math("mroot",part("e"),part("deg"));
      if (name === "sSup") return math("msup",part("e"),part("sup"));
      if (name === "sSub") return math("msub",part("e"),part("sub"));
      if (name === "sSubSup") return math("msubsup",part("e"),part("sub"),part("sup"));
      if (name === "limUpp" || name === "limLow") return math(name === "limUpp" ? "mover" : "munder",part("e"),part("lim"));
      if (name === "d") return math("mrow",math("mo",prop("begChr","(")),...kids.map(convert),math("mo",prop("endChr",")")));
      if (name === "nary") return math("mrow",math("munderover",math("mo",prop("chr","∫")),part("sub"),part("sup")),part("e"));
      if (name === "mr") return math("mtr",...kids.map(n => math("mtd",convert(n))));
      return math(name === "m" ? "mtable" : "mrow", ...kids.map(convert));
    }
    return math("math",convert(root));
  }

  const channels = new WeakMap();
  const loadingPages = new WeakSet();
  async function loadWebPage(frame, url, presenting, scope) {
    if(loadingPages.has(frame))return;
    loadingPages.add(frame);
    const policy = "default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'";
    const bridge = presenting ? "<script>" + frameArrows +
      "addEventListener('contextmenu',e=>{e.preventDefault();parent.postMessage({type:'studio-contextmenu',x:e.clientX/innerWidth,y:e.clientY/innerHeight},'*')});addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.defaultPrevented&&!document.querySelector('dialog[open]'))parent.postMessage({type:'studio-web-exit'},'*')});<\/script>" : "";
    try {
      const response = await fetch(url);
      if (!response.ok) throw Error("无法读取网页");
      const html = await response.text();
      const cache=scope ? await StudioWebStorage.prepare(frame,scope,()=>loadWebPage(frame,url,presenting,scope)) : null;
      frame.srcdoc = '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' +
        policy + (cache ? "; connect-src "+cache.url : "") + '">' + (cache?.script || "") + bridge + html;
    } catch {
      frame.srcdoc = "<!doctype html><p>无法载入网页或本机记录，请重新打开此页。</p>";
    } finally {
      loadingPages.delete(frame);
    }
  }
  function webPage(slide, assetURL, interactive, presenting, scope) {
    const frame = document.createElement("iframe");
    frame.className = "web-page-frame";
    frame.dataset.asset = slide.webPage;
    frame.dataset.cacheScope=scope?JSON.stringify(scope):"";
    frame.title = slide.title || "网页";
    frame.setAttribute("sandbox", interactive ? "allow-scripts allow-forms" : "");
    frame.referrerPolicy = "no-referrer";
    if (interactive) frame.allowFullscreen = true;
    else { frame.inert = true; frame.tabIndex = -1; }
    loadWebPage(frame,assetURL(slide.webPage),presenting,scope);
    return frame;
  }
  function create(obj, live, wheelNavigation = false) {
    if (!live) {
      const card = document.createElement("div");
      card.className = "component-card";
      card.textContent = "▷   " + obj.name;
      return card;
    }
    const frame = document.createElement("iframe");
    frame.className = "component-frame";
    frame.title = obj.name;
    frame.setAttribute("sandbox", "allow-scripts");
    frame.referrerPolicy = "no-referrer";
    const params = JSON.stringify(obj.parameters || {}).replaceAll(
      "<",
      "\\u003c",
    );
    const policy =
      "default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'";
    const wheelBridge = wheelNavigation
      ? frameArrows + slideWheelDelta.toString() +
        ";addEventListener('load',()=>addEventListener('wheel',event=>{" +
        "const delta=slideWheelDelta(event);if(!delta)return;event.preventDefault();" +
        "parent.postMessage({type:'studio-wheel',delta},'*');" +
        "},{passive:false}),{once:true});" +
        "addEventListener('contextmenu',e=>{e.preventDefault();parent.postMessage({type:'studio-contextmenu',x:e.clientX/innerWidth,y:e.clientY/innerHeight},'*')});"
      : "";
    const bridge =
      "window.studioFormula=" + officeFormula.toString() +
      ";addEventListener('DOMContentLoaded',()=>{for(const block of document.querySelectorAll('script[type=\"application/omml+xml\"]')){" +
      "const math=window.studioFormula(block.textContent.trim());if(math)block.replaceWith(math)}});" +
      "window.studioParams=" +
      params +
      ";addEventListener('message',e=>{if(e.source===parent&&e.data?.type==='studio-action')dispatchEvent(new CustomEvent('studio-action',{detail:e.data.action}))});" +
      wheelBridge;
    frame.srcdoc =
      '<!doctype html><meta charset=utf-8><meta http-equiv="Content-Security-Policy" content="' +
      policy +
      '"><style>html,body{margin:0;width:100%;height:100%}</style><script>' +
      bridge +
      "<\/script>" +
      obj.html;
    const state = { ready: false, pending: [] };
    channels.set(frame, state);
    frame.addEventListener("load", () => {
      state.ready = true;
      for (const action of state.pending.splice(0)) send(frame, action);
    });
    return frame;
  }
  function send(frame, action) {
    const state = channels.get(frame);
    if (!state) return;
    if (!state.ready) state.pending.push(action);
    else
      frame.contentWindow?.postMessage({ type: "studio-action", action }, "*");
  }
  return { create, send, webPage, officeFormula };
})();
