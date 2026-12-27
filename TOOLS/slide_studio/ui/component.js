function slideWheelDelta(event) {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)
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

// Shared verbatim with sandboxed frames. A receiver usually looks like a
// keyboard, so preserve controls that already use these keys for editing.
function slideNavigationKey(event, pointerRange = null) {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
    return "";
  const key = !event.key || event.key==="Unidentified" ? event.code : event.key;
  if (!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown","PageUp","PageDown",
        "MediaTrackPrevious","MediaTrackNext"].includes(key)) return "";
  const target = event.target;
  // A mouse-operated slider often retains focus after a drag. A subsequent
  // presenter press must not silently change the animation's parameters.
  if (pointerRange && target === pointerRange && key !== "ArrowUp" && key !== "ArrowDown") return key;
  if (target instanceof Element && (target.isContentEditable ||
    target.closest('input,textarea,select,audio,video,[role="textbox"],[role="combobox"],[role="slider"],[role="spinbutton"],[role="tablist"],[role="listbox"],[role="menu"],[role="radiogroup"]'))) return "";
  return key;
}

// Also serialized into the two sandboxed slide frames. Keep this self-contained.
// Observe contacts without cancelling the strokes, sliders or drags they drive.
function guardPresenterHold(...roots) {
  const events = new AbortController();
  const listen = (name, handler) => {
    for (const root of roots) root.addEventListener(name, handler, {capture:true, signal:events.signal});
  };
  const contactInput = e => e.pointerType === "touch" || e.pointerType === "pen" ||
    e.sourceCapabilities?.firesTouchEvents;
  let press;
  function near(e) {
    return press && (press.up == null || e.timeStamp - press.up < 750) &&
      Math.hypot(e.clientX - press.x, e.clientY - press.y) <= 24;
  }
  listen("pointerdown", e => {
    if (!e.isPrimary) return;
    // A driver can emit a secondary mouse down while the finger is still resting.
    if (e.button === 2 && near(e) && press.up == null) return;
    press = contactInput(e) && e.button === 0
      ? {id:e.pointerId, x:e.clientX, y:e.clientY, start:e.timeStamp} : null;
  });
  function finish(e) {
    if (press && e.pointerId === press.id) press.up = e.timeStamp;
  }
  listen("pointerup", finish);
  listen("pointercancel", finish);
  listen("contextmenu", e => {
    // Some WebViews report a MouseEvent after the contact has ended.
    if (!contactInput(e) && !(e.button === 2 && near(e))) return;
    if (near(e)) press.menu = true;
    e.preventDefault();
    e.stopImmediatePropagation();
  });
  listen("click", e => {
    if (!e.detail || !near(e)) return;
    const held = press.menu || (e.currentTarget !== window &&
      (press.up ?? e.timeStamp) - press.start >= 500);
    press = null;
    if (!held) return;
    // Releasing a stationary long press must not advance the slide.
    e.preventDefault();
    e.stopImmediatePropagation();
  });
  return () => events.abort();
}

/* Interactive content runs in a document with a separate, opaque origin. */
const StudioComponent = (() => {
  // Register after the embedded page has installed its own keyboard handlers.
  const frameNavigation = `(${guardPresenterHold.toString()})(window);
  addEventListener("load", () => {
    const navigationKey = ${slideNavigationKey.toString()};
    let pointerRange = null;
    addEventListener("pointerdown", event => {
      pointerRange = event.target.closest?.('input[type="range"]') || null;
    }, true);
    addEventListener("focusout", event => {
      if (event.target === pointerRange) pointerRange = null;
    }, true);
    addEventListener("keydown", event => {
      if (event.key === "Escape" && !event.isComposing && !event.repeat &&
          !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey &&
          !document.querySelector("dialog[open]") && !document.fullscreenElement) {
        // The page may consume Escape in a later handler, e.g. to close a tool.
        requestAnimationFrame(() => {
          if (!event.defaultPrevented && !document.querySelector("dialog[open]"))
            parent.postMessage({type:"studio-web-exit"}, "*");
        });
        return;
      }
      const key = navigationKey(event, pointerRange);
      if (!key || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      // Stepping back can replace this frame. Finish dispatching the key before
      // asking the player to unmount the focused component.
      if (!event.repeat) requestAnimationFrame(() => {
        parent.postMessage({type:"studio-arrow",key}, "*");
      });
    });
  }, {once:true});`;
  function officeFormula(xml, markSlots=false) {
    const ns = "http://schemas.openxmlformats.org/officeDocument/2006/math";
    const root = new DOMParser().parseFromString(xml, "application/xml").documentElement;
    if (root.namespaceURI !== ns || !["oMath", "oMathPara"].includes(root.localName)) return null;
    const slots = markSlots ? new Map([...root.getElementsByTagNameNS(ns,"t")].map((el,i)=>[el,i])) : null;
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
      if (name === "t") {
        const text=math("mtext",node.textContent || (markSlots?"□":""));
        if(slots)text.dataset.leaf=slots.get(node);
        return text;
      }
      if (name === "f") return math("mfrac",part("num"),part("den"));
      if (name === "rad") return prop("degHide","0") === "1" || !part("deg").textContent
        ? math("msqrt",part("e")) : math("mroot",part("e"),part("deg"));
      if (name === "sSup") return math("msup",part("e"),part("sup"));
      if (name === "sSub") return math("msub",part("e"),part("sub"));
      if (name === "sSubSup") return math("msubsup",part("e"),part("sub"),part("sup"));
      if (name === "limUpp" || name === "limLow") return math(name === "limUpp" ? "mover" : "munder",part("e"),part("lim"));
      if (name === "d") return math("mrow",math("mo",prop("begChr","(")),...kids.map(convert),math("mo",prop("endChr",")")));
      if (name === "nary") return math("mrow",math("munderover",math("mo",prop("chr","∫")),part("sub"),part("sup")),part("e"));
      if (name === "acc") return math("mover",part("e"),math("mo",prop("chr","ˆ")));
      if (name === "bar") return math(prop("pos","top")==="bot"?"munder":"mover",part("e"),math("mo","¯"));
      if (name === "eqArr") return math("mtable",...kids.map(n=>math("mtr",math("mtd",convert(n)))));
      if (name === "mr") return math("mtr",...kids.map(n => math("mtd",convert(n))));
      return math(name === "m" ? "mtable" : "mrow", ...kids.map(convert));
    }
    return math("math",convert(root));
  }

  const channels = new WeakMap();
  const loadingPages = new WeakSet();
  function editorZoomEvents() {
    addEventListener("wheel", event => {
      if (!event.ctrlKey) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      parent.postMessage({type:"keye-editor-component", op:"zoom", delta:event.deltaY, mode:event.deltaMode,
        x:event.clientX / innerWidth, y:event.clientY / innerHeight}, "*");
    }, {capture:true, passive:false});
  }
  function frameWheel(manual, deltaFor) {
    addEventListener("contextmenu", event => {
      event.preventDefault();
      parent.postMessage({type:"studio-contextmenu", x:event.clientX/innerWidth, y:event.clientY/innerHeight}, "*");
    });
    addEventListener("load", () => addEventListener("wheel", event => {
      const delta = deltaFor(event), root = document.scrollingElement;
      if (!delta || document.querySelector("dialog[open]")) return;
      // The document itself can scroll even with the default overflow:visible.
      if (root && root.scrollHeight > root.clientHeight + 1 &&
          !/^(hidden|clip)$/.test(getComputedStyle(root).overflowY)) return;
      const advance = () => parent.postMessage({type:"studio-wheel", delta}, "*");
      if (manual) setTimeout(() => { if (!event.defaultPrevented) advance(); }, 0);
      else { event.preventDefault(); advance(); }
    }, {passive:false}), {once:true});
  }
  function presenterBridge(manual) {
    return frameNavigation + "("+frameWheel.toString()+")("+manual+","+slideWheelDelta.toString()+");";
  }
  async function loadWebPage(frame, url, presenting, scope) {
    if(loadingPages.has(frame))return;
    loadingPages.add(frame);
    const policy = "default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'";
    const bridge = presenting ? "<script>" + presenterBridge(true) + "<\/script>" :
      frame.inert ? "" : "<script>("+editorZoomEvents.toString()+")();<\/script>";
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
  function editorFrameEvents() {
    let pointer=null, area=false;
    function tell(op,e) {
      parent.postMessage({type:"keye-editor-component",op,pointer:e.pointerId,x:e.clientX/innerWidth,y:e.clientY/innerHeight,
        hasControls:op==="menu" && !!document.querySelector('button,input,select,textarea,[role="button"],[role="slider"]')}, "*");
    }
    // A pointer can enter a sandboxed frame without entering its parent layer.
    let lastEnter=-Infinity;
    function signalHover(e){
      if(e.pointerType==="touch" || e.buttons || performance.now()-lastEnter<80)return;
      lastEnter=performance.now();
      tell("enter",e);
    }
    addEventListener("pointerover",e=>{if(!e.relatedTarget)signalHover(e);},true);
    addEventListener("pointerout",e=>{
      if(!e.relatedTarget){lastEnter=-Infinity;tell("leave",e);}
    },true);
    addEventListener("pointerdown",e=>{
      area=e.altKey && !e.ctrlKey && !e.metaKey && e.button===0;
      if(area){
        e.preventDefault();
        e.stopImmediatePropagation();
      }else if(e.button===0)tell("select",e);
      if(area){
        pointer=e.pointerId;
        document.documentElement.setPointerCapture(pointer);
        tell("area-left",e);
      }
    },true);
    addEventListener("pointermove",e=>{
      if(e.pointerId===pointer){
        if(area)e.stopImmediatePropagation();
        tell("move",e);
      }else signalHover(e);
    },true);
    function finish(e){
      if(e.pointerId!==pointer)return;
      pointer=null;
      if(area)e.stopImmediatePropagation();
      tell(e.type==="pointerup"?"end":"cancel",e);
    }
    for(const type of ["pointerup","pointercancel","lostpointercapture"])addEventListener(type,finish,true);
    addEventListener("keydown",e=>{
      if(area && pointer!==null && e.key==="Escape"){
        tell("cancel",{clientX:0,clientY:0});
        pointer=null;
      }
    },true);
    addEventListener("click",e=>{
      if(area && e.detail){e.preventDefault();e.stopImmediatePropagation();}
    },true);
    addEventListener("contextmenu",e=>{e.preventDefault();if(!area || !e.button)tell("menu",e);},true);
  }
  // This function is serialised into the sandbox. Explicit state only: never
  // scrape inputs, HTML or the storage of a live page.
  function playbackBridge(mode, saved, remember, guided, local) {
    window.studioPlaybackMode = mode;
    window.studioInitialState = saved;
    let claimed = !guided && (mode === "hybrid" || mode === "interactive");
    const tell = (type, state) => parent.postMessage({type, state}, "*");
    // Only the opening demonstration is cancellable. A scene's rendering
    // loop, subsequent user input and unrelated timers must keep working.
    const intro = new AbortController();
    if (claimed || saved !== null) intro.abort();
    window.studioIntroSignal = intro.signal;
    window.studioIntro = draw => {
      if (intro.signal.aborted || typeof draw !== "function") return;
      let start;
      const tick = time => {
        if (intro.signal.aborted) return;
        start ??= time;
        if (draw((time-start)/1000) !== false && !intro.signal.aborted) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    };
    // Explicit scene clock. Avoid patching global timers or freezing the
    // entire frame, which also runs the component's action handlers.
    let newSegment = () => {};
    if (mode === "auto" || mode === "step") {
      let start = performance.now(), offset = 0, rate = 1, paused = false, ready = false;
      const expose = () => {
        if (local && !ready) { ready=true; tell("studio-clock-ready"); }
      };
      const elapsed = () => offset + (paused ? 0 : (performance.now()-start)*rate/1000);
      window.studioClock = Object.freeze({
        now() { expose(); return elapsed(); },
        get paused() { return paused; },
        get rate() { return rate; },
      });
      const motions = () => [...document.querySelectorAll("[data-studio-motion]")].flatMap(n => n.getAnimations());
      function sync(reset) {
        if (!local) return;
        for (const animation of motions()) {
          expose();
          if (reset) animation.currentTime = 0;
          animation.playbackRate = rate;
          if (paused) animation.pause();
          else if (reset || animation.playState === "paused") animation.play();
        }
      }
      if (local) {
        // Some WebView2 versions create CSS animations on first layout.
        addEventListener("DOMContentLoaded", () => requestAnimationFrame(() => sync(false)), {once:true});
        addEventListener("animationstart", e => {
          if (e.target?.hasAttribute?.("data-studio-motion")) sync(false);
        }, true);
      }
      newSegment = () => {
        offset = 0;
        start = performance.now();
        if (local) queueMicrotask(() => sync(true));
      };
      addEventListener("message", e => {
        if (!local || e.source !== parent || e.data?.type !== "studio-clock") return;
        const {reset, speed, pause} = e.data;
        offset = reset ? 0 : elapsed();
        start = performance.now();
        paused = !!pause;
        if ([0.5,1,1.5,2].includes(speed)) rate = speed;
        sync(reset);
        dispatchEvent(new CustomEvent("studio-playback", {detail:{reset:!!reset,paused,rate}}));
      });
    }
    window.studioSaveState = value => {
      if (!remember) return false;
      try {
        const state = JSON.stringify(value);
        if (!state || state.length > 16384) return false;
        tell("studio-state", state);
        return true;
      } catch { return false; }
    };
    const take = window.studioTakeControl = () => {
      if (claimed || (mode !== "interactive" && mode !== "hybrid")) return;
      claimed = true;
      tell("studio-manual");
      intro.abort();
    };
    if (mode === "interactive" || mode === "hybrid") {
      let start;
      const transport = e => e.target?.closest?.("[data-studio-transport]");
      for (const name of ["input","change","click","submit"]) {
        addEventListener(name, e => {
          if (e.isTrusted && !transport(e) && (name !== "click" || ![document.body,document.documentElement].includes(e.target))) take();
        }, true);
      }
      addEventListener("pointerdown", e => {
        if (e.isTrusted && e.button === 0 && !transport(e)) start = [e.pointerId, e.clientX, e.clientY];
      }, true);
      addEventListener("pointermove", e => {
        if (e.isTrusted && start && e.pointerId === start[0] && e.buttons &&
            Math.hypot(e.clientX-start[1],e.clientY-start[2]) >= 3) take();
      }, true);
      for (const name of ["pointerup","pointercancel"]) addEventListener(name, () => {start = null;}, true);
      addEventListener("wheel", e => {
        // Wait until even late-registered scene handlers have handled zoom.
        if (e.isTrusted && !transport(e)) setTimeout(() => {
          if (e.defaultPrevented) take();
        },0);
      }, {capture:true, passive:true});
    }
    addEventListener("message", e => {
      if (e.source !== parent || e.data?.type !== "studio-action" || claimed || mode === "interactive") return;
      if (mode === "auto" && !e.data.entry) return;
      if (mode === "hybrid") intro.abort();
      newSegment();
      dispatchEvent(new CustomEvent("studio-action", {detail:e.data.action}));
    });
  }
  // The pointer-transparent frame stays inert. Only these native buttons,
  // mounted after the scene confirms a clock, intercept a presentation click.
  function localControls(frame, preset) {
    const bar = document.createElement("div");
    bar.className = "component-transport";
    bar.setAttribute("role","group");
    bar.setAttribute("aria-label",frame.title + " 局部播放");
    let paused = false, speed = 1, toggle, rate;
    function update(reset = false) {
      if (toggle) toggle.textContent = paused ? "继续" : "暂停";
      if (rate) rate.textContent = speed + "×";
      frame.contentWindow?.postMessage({type:"studio-clock", pause:paused, speed, reset}, "*");
      frame.dispatchEvent(new CustomEvent("studio-local-playback", {bubbles:true}));
    }
    function button(label, action) {
      const b = document.createElement("button");
      b.type="button"; b.textContent=label;
      b.addEventListener("click", e => {
        e.stopPropagation();
        action();
        if (e.detail) b.blur();
      });
      bar.append(b);
      return b;
    }
    if (preset !== "replay") toggle = button("暂停", () => {paused=!paused;update();});
    if (preset !== "pause") button("重播", () => {paused=false;update(true);});
    if (preset === "full") {
      rate = button("1×", () => {speed=speed===2 ? 0.5 : speed+0.5;update();});
      rate.title = "切换播放速度";
    }
    frame.after(bar);
    return bar;
  }
  window.addEventListener("message", e => {
    if (e.data?.type !== "studio-clock-ready" && e.data?.type !== "studio-libraries-ready") return;
    const frame = [...document.querySelectorAll("iframe.component-frame")].find(f => f.contentWindow === e.source);
    const state = channels.get(frame);
    if (e.data.type === "studio-libraries-ready") {
      state?.librariesReady?.();
      return;
    }
    if (state?.local && !state.bar) state.bar = localControls(frame, state.local);
  });
  function create(obj, live, wheelNavigation = false, editing = false, resume = null, assetURL = null, preview = false) {
    if (!live) {
      const card = document.createElement("div");
      card.className = "component-card";
      card.textContent = "▷   " + obj.name;
      return card;
    }
    const frame = document.createElement("iframe");
    frame.className = "component-frame";
    frame.title = obj.name;
    const mode = obj.playbackMode || "legacy";
    if (mode === "auto" || mode === "step") {
      frame.style.pointerEvents = "none";
      frame.tabIndex = -1;
      frame.inert = true;
    }
    frame.setAttribute("sandbox", "allow-scripts");
    frame.referrerPolicy = "no-referrer";
    const params = JSON.stringify(obj.parameters || {}).replaceAll(
      "<",
      "\\u003c",
    );
    const policy =
      "default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'";
    const wheelBridge = wheelNavigation
      ? presenterBridge(mode === "interactive" || mode === "hybrid") : "";
    const local = (mode === "step" || mode === "auto") && obj.localPlayback;
    const config = [mode, resume?.value ?? null, !!obj.rememberState &&
      (mode === "interactive" || mode === "hybrid"), !resume?.manual, !!local];
    const setup = ";(" + playbackBridge.toString() + ")(..." +
      JSON.stringify(config).replaceAll("<", "\\u003c") + ");";
    const bridge =
      "window.studioFormula=" + officeFormula.toString() +
      ";addEventListener('DOMContentLoaded',()=>{for(const block of document.querySelectorAll('script[type=\"application/omml+xml\"]')){" +
      "const math=window.studioFormula(block.textContent.trim());if(math)block.replaceWith(math)}});" +
      "window.studioParams=" +
      params +
      setup +
      // Let the child finish the Escape key sequence before removing its frame.
      (preview ? "addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.isComposing)e.preventDefault()},true);" +
        "addEventListener('keyup',e=>{if(e.key==='Escape'&&!e.isComposing&&e.isTrusted)" +
        "requestAnimationFrame(()=>parent.postMessage({type:'keye-preview-close'},'*'))},true);" : "") +
      wheelBridge + (editing ? ";("+editorZoomEvents.toString()+")();("+editorFrameEvents.toString()+")();" : "");
    const head =
      '<!doctype html><meta charset=utf-8><meta http-equiv="Content-Security-Policy" content="' +
      policy +
      '"><style>html,body{margin:0;width:100%;height:100%}</style><script>' +
      bridge + "<\/script>";
    const state = { ready: false, pending: [], mode, manual:!!resume?.manual, local };
    channels.set(frame, state);
    const ready = () => {
      state.ready = true;
      if (mode === "auto" && obj.entryAction)
        frame.contentWindow?.postMessage({type:"studio-action", action:obj.entryAction, entry:true}, "*");
      for (const action of state.pending.splice(0)) send(frame, action);
    };
    if (obj.dependencies?.length) {
      // Ignore the initial about:blank load. Only the real child can accept actions.
      state.librariesReady = ready;
      StudioLibraries.scripts(obj.dependencies, assetURL).then(scripts=>{
        frame.srcdoc = head + scripts +
          '<script>addEventListener("load",()=>parent.postMessage({type:"studio-libraries-ready"},"*"),{once:true})<\/script>' +
          obj.html;
      }).catch(()=>{
        state.pending.length=0;
        state.manual=true;
        frame.dataset.resourceError="true";
        frame.srcdoc='<meta charset=utf-8><p role="alert" style="font:18px system-ui;color:#92360d">离线资源缺失或校验失败，请用原始文稿重新导出。</p>';
      });
    } else {
      frame.srcdoc = head + obj.html;
      frame.addEventListener("load",ready);
    }
    return frame;
  }
  function send(frame, action) {
    const state = channels.get(frame);
    if (!state || state.manual || state.mode === "interactive" || state.mode === "auto") return;
    if (!state.ready) state.pending.push(action);
    else
      frame.contentWindow?.postMessage({ type: "studio-action", action }, "*");
  }
  function takeControl(frame) {
    const state = channels.get(frame);
    if (!state || !["interactive","hybrid"].includes(state.mode)) return false;
    state.manual = true;
    state.pending.length = 0;
    return true;
  }
  return { create, send, takeControl, webPage, officeFormula };
})();
