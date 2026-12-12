/* Shared by the editor, presenter and exported offline document. */
window.Classpage = (() => {
  const el = (tag, cls) =>
    Object.assign(document.createElement(tag), { className: cls || "" });
  const initialStyles = new WeakMap();
  function formula(text) {
    if (!text.trimStart().startsWith("<math")) return null;
    const tree = new DOMParser().parseFromString(text, "application/xml");
    const allowed = new Set(
      "math mrow mi mn mo mtext mfrac msqrt mroot msub msup msubsup mover munder munderover mtable mtr mtd mspace".split(
        " ",
      ),
    );
    const copy = (node) => {
      if (node.nodeType === 3) return document.createTextNode(node.textContent);
      if (!allowed.has(node.localName)) throw Error("Unsupported math");
      const n = document.createElementNS(
        "http://www.w3.org/1998/Math/MathML",
        node.localName,
      );
      for (const child of node.childNodes) n.append(copy(child));
      return n;
    };
    try {
      return copy(tree.documentElement);
    } catch {
      return null;
    }
  }
  const fontFamily=StudioRichText.family;

  // Keep the editable text in the ordinary text property. Only reuse measured
  // runs while their offsets are valid. Rewrites flow within the source box.
  function renderNativeText(face,obj) {
    const layout=obj.pptText, base=layout?.original;
    if(!base || !Array.isArray(layout.lengths) || !Array.isArray(layout.lines) ||
       !layout.lines.length || layout.lines.length>500 || !(layout.width>0 && layout.height>0))return false;
    const text=obj.text;
    const parts=text.split("\n");
    if(parts.length!==layout.lengths.length || obj.align!==base.align || obj.size!==base.size ||
       parts.some((part,i)=>part.length!==layout.lengths[i])){
      // Reflow edited paragraphs using the current text, without losing their
      // animation targets or resurrecting the original wording.
      for(const value of parts){
        const paragraph=el("div","ppt-paragraph");
        paragraph.textContent=value;
        if(!value)paragraph.append(el("br"));
        face.append(paragraph);
      }
      return true;
    }
    const svg=key=>document.createElementNS("http://www.w3.org/2000/svg",key);
    const root=svg("svg");
    root.setAttribute("viewBox","0 0 "+layout.width+" "+layout.height);
    root.setAttribute("preserveAspectRatio","none");
    root.setAttribute("aria-label",text);
    root.classList.add("ppt-text");
    const paragraphs=[];
    for(const line of layout.lines) {
      if(!line || !Number.isInteger(line.paragraph) || line.paragraph<0 || line.paragraph>500 ||
        !Array.isArray(line.runs) || !line.runs.length || !Number.isFinite(line.top+line.height))return false;
      while(paragraphs.length<=line.paragraph){
        const group=svg("g");group.classList.add("ppt-paragraph");
        paragraphs.push(group);root.append(group);
      }
      const row=svg("g");paragraphs[line.paragraph].append(row);
      let size=0;
      for(const r of line.runs){
        if(!r || !Number.isFinite(r.x+r.width+r.size+r.shift) || !Number.isInteger(r.start) ||
          !Number.isInteger(r.end) || r.start<0 || r.end>text.length || r.start>=r.end)return false;
        if(!r.shift)size=Math.max(size,r.size);
      }
      const em=size||obj.size;
      const baseline=line.top+line.height-em*(line.height>em*1.9 ? .42 : line.height>em*1.35 ? .35 : .22);
      for(const r of line.runs) {
        const part=svg("text");
        part.setAttribute("x",r.x);
        part.setAttribute("y",baseline-r.size*r.shift);
        if(r.width>0){
          part.setAttribute("textLength",r.width);
          part.setAttribute("lengthAdjust","spacingAndGlyphs");
        }
        Object.assign(part.style,{
          fontFamily:fontFamily(obj.font===base.font?r.font:obj.font),
          fontSize:r.size*(r.shift ? .65 : 1)+"px",
          fontWeight:(obj.bold===base.bold?r.bold:obj.bold)?"700":"400",
          fontStyle:r.italic?"italic":"normal",
          textDecoration:r.underline?"underline":"none",
          fill:obj.color===base.color && /^#[0-9a-f]{6}$/i.test(r.color)?r.color:obj.color,
          whiteSpace:"pre"
        });
        part.textContent=text.slice(r.start,r.end);row.append(part);
      }
    }
    // WPS allows lines to extend past the original shape, e.g. an overflowing
    // last line in a fixed-height text frame. Clip at the slide, not the frame.
    face.style.overflow="visible";
    face.append(root);
    return true;
  }
  function renderObject(obj, assetURL, live = false, wheelNavigation = false, resume = null) {
    const box = el("div", "layer"),
      face = el("div", "visual");
    if (obj.shape) face.dataset.geometry = obj.shape;
    if (obj.pptHidden) box.style.display="none";
    Object.assign(box.style, {
      left: obj.x + "px",
      top: obj.y + "px",
      width: obj.w + "px",
      height: obj.h + "px",
      transform: "rotate(" + obj.rotation + "deg)",
    });
    box.append(face);
    const nativeSkin =
      !obj.richChanged && obj.asset &&
      obj.original &&
      Object.keys(obj.original).every((k) => obj.original[k] === obj[k]);
    if(nativeSkin || obj.pptText) {
      // A 4px grid is integral at Windows 125%, 150% and 175%. Keep the
      // remainder in a transform so Chromium cannot round it before stage zoom.
      const left=Math.floor(obj.x/4)*4,top=Math.floor(obj.y/4)*4;
      box.style.left=left+"px";box.style.top=top+"px";
      box.style.transform="translate("+(obj.x-left)+"px,"+(obj.y-top)+"px) rotate("+obj.rotation+"deg)";
    }
    if (obj.type === "ink") {
      box.classList.add("ink-object");
      face.append(inkCanvas(obj));
    } else if (obj.type === "component") {
      if (!live && obj.poster) {
        const img = el("img");
        img.src = assetURL(obj.poster);
        img.alt = obj.name;
        img.draggable = false;
        face.append(img);
      } else face.append(StudioComponent.create(obj, live, wheelNavigation, false, resume));
    } else if (nativeSkin || (obj.type === "image" && obj.asset)) {
      const img = el("img");
      if(nativeSkin)img.classList.add("ppt-raster");
      img.src = assetURL(obj.asset);
      img.alt = obj.name;
      img.draggable = false;
      face.append(img);
    } else if (["video", "audio"].includes(obj.type) && obj.asset) {
      const media = el(obj.type);
      media.controls = true;
      media.preload = "none";
      if (obj.type === "video" && obj.poster)
        media.poster = assetURL(obj.poster);
      media.src = assetURL(obj.asset);
      face.append(media);
    } else {
      Object.assign(face.style, {
        background: obj.fill,
        color: obj.color,
        fontSize: obj.size + "px",
        fontFamily: fontFamily(obj.font),
        fontWeight: obj.bold ? "700" : "400",
        textAlign: obj.align,
      });
      if (obj.type === "ellipse") face.style.borderRadius = "50%";
      if (obj.type === "arrow" && !obj.shape)
        face.style.clipPath =
          "polygon(0 28%,85% 28%,85% 0,100% 50%,85% 100%,85% 72%,0 72%)";
      if (obj.type === "table") {
        const table = el("table");
        for (const line of obj.text.split("\n")) {
          const tr = table.insertRow();
          for (const v of line.split("\t")) tr.insertCell().textContent = v;
        }
        face.append(table);
      } else if (obj.type === "chart") {
        const rows = obj.text
          .split("\n")
          .map((l) => l.split("\t"))
          .map(([label, v]) => [label, Number(v)])
          .filter(([, v]) => Number.isFinite(v));
        const max = Math.max(1, ...rows.map(([, v]) => Math.abs(v)));
        for (const [label, v] of rows) {
          const row = el("div", "bar-row");
          const tag = el("span");
          tag.textContent = label;
          const bar = el("i");
          bar.style.width = (Math.abs(v) / max) * 55 + "%";
          bar.style.background = obj.color;
          row.append(tag, bar, document.createTextNode(String(v)));
          face.append(row);
        }
      } else {
        if(obj.poster && Array.isArray(obj.pptDecoration) && obj.fill==="transparent"){
          const [x,y,w,h]=obj.pptDecoration;
          Object.assign(face.style,{backgroundImage:'url("'+assetURL(obj.poster)+'")',
            backgroundSize:w*100+"% "+h*100+"%",backgroundRepeat:"no-repeat",
            backgroundPosition:(w===1?0:100*x/(1-w))+"% "+(h===1?0:100*y/(1-h))+"%"});
        }
        if(obj.type==="text" && !obj.richChanged && renderNativeText(face,obj))return box;
        if(obj.richText?.version===1){
          StudioRichText.mount(face,obj);
          return box;
        }
        face.textContent = obj.text;
        if (obj.type === "text" && obj.original?.text === obj.text && Array.isArray(obj.pptLines)) {
          face.textContent = obj.pptLines.join("\n");
          face.style.whiteSpace = "pre";
        }
        if (obj.type === "formula") {
          face.style.fontFamily = '"Cambria Math",serif';
          const math = obj.omml ? StudioComponent.officeFormula(obj.omml) : formula(obj.text);
          if (math && /^(宋体|simsun|times new roman)$/i.test(obj.font))
            for(const t of math.querySelectorAll("mtext"))t.style.fontFamily=fontFamily(obj.font);
          if (math) face.replaceChildren(math);
          if (!obj.text.trim() && !math?.textContent) face.classList.add("empty-equation");
        }
      }
    }
    return box;
  }
  function styleCanvas(canvas, deck, slide, assetURL) {
    canvas.className = "slide-canvas";
    Object.assign(canvas.style, {
      width: deck.width + "px",
      height: deck.height + "px",
      backgroundColor: slide.background,
      backgroundImage: slide.backdrop
        ? 'url("' + assetURL(slide.backdrop) + '")'
        : "none",
    });
  }
  function mount(
    canvas,
    deck,
    slide,
    assetURL,
    live = false,
    wheelNavigation = false,
    editWebPage = false,
    scope = null,
    restored = null,
  ) {
    const interactive = live || editWebPage;
    const oldFrame = canvas.querySelector(":scope > .web-page-frame");
    const cacheScope=interactive && scope && slide.webPage ? {...scope,asset:slide.webPage} : null;
    const reuse = slide.webPage && oldFrame?.dataset.asset === slide.webPage &&
      oldFrame.dataset.cacheScope === (cacheScope?JSON.stringify(cacheScope):"") &&
      canvas.classList.contains("adaptive-web-page") === interactive;
    if (reuse) {
      for (const node of [...canvas.children]) if (node !== oldFrame) node.remove();
    } else canvas.replaceChildren();
    styleCanvas(canvas, deck, slide, assetURL);
    if (slide.webPage) {
      canvas.classList.toggle("adaptive-web-page",interactive);
      if (!reuse) canvas.append(StudioComponent.webPage(slide,assetURL,interactive,wheelNavigation,cacheScope));
    }
    for (const id of slide.order) {
      const box = renderObject(slide.elements[id], assetURL, live, wheelNavigation, restored?.get(id));
      box.dataset.object = id;
      canvas.append(box);
    }
  }
  function enabled(slide, s, manual) {
    if (s.effect !== "component") return true;
    const mode = slide.elements[s.target]?.playbackMode;
    return mode !== "interactive" && mode !== "auto" &&
      !(mode === "hybrid" && manual?.has(s.target));
  }
  // Establish click boundaries BEFORE dropping suppressed actions. This
  // preserves a sibling 'with' reveal without inheriting a skipped delay.
  function groups(steps, accepts = null) {
    const out = [[]];
    let group = out[0],
      last = 0,
      end = 0;
    for (const step of steps) {
      if (step.pptTrigger) continue;
      if (step.trigger === "click") {
        group = [];
        out.push(group);
        last = 0;
        end = 0;
      }
      if (accepts && !accepts(step)) continue;
      const t =
        (step.trigger === "after" ? end : step.trigger === "with" ? last : 0) +
        step.delay;
      group.push({ ...step, time: t });
      last = t;
      end = t + step.duration;
    }
    return out;
  }
  function timeline(slide, manual, keepSlots = false) {
    const all = groups(slide.steps, s => enabled(slide, s, manual));
    return keepSlots ? all : all.filter((g,i) => i === 0 || g.length);
  }
  function animate(
    canvas,
    slide,
    stepIndex,
    instant = false,
    replayActions = false,
    blocks = null,
    retained = null,
  ) {
    const sequence = blocks || timeline(slide),
      timers = [],
      running = [],
      textRuns = [];
    const box = {
      w: parseFloat(canvas.style.width),
      h: parseFloat(canvas.style.height),
    };
    const nodes = new Map(
      [...canvas.querySelectorAll("[data-object]")].map((n) => [
        n.dataset.object,
        n.firstChild,
      ]),
    );
    function targets(s) {
      const node=nodes.get(s.target), range=s.pptParagraph;
      if(Array.isArray(range) && range.length===2 && range.every(Number.isInteger)) {
        const layers=studioParagraphLayers(node,slide.elements[s.target]);
        if(layers && range[0]>=0 && range[0]<=range[1] && range[1]<layers.length) return layers.slice(range[0],range[1]+1);
      }
      return [node];
    }
    const animatedNodes=new Set(nodes.values());
    for(const s of slide.steps)for(const node of targets(s))animatedNodes.add(node);
    for (const node of animatedNodes) {
      if (!initialStyles.has(node)) initialStyles.set(node, node.style.cssText);
      node.style.cssText = initialStyles.get(node);
      const counter = node.querySelector(".number-reveal");
      if (counter) counter.remove();
    }
    const seen = new Set();
    for (const s of slide.steps) {
      for(const node of targets(s)){
        if (!seen.has(node) && StudioMotion.describe(s.effect).group === "in") node.style.visibility = "hidden";
        seen.add(node);
      }
    }
    function apply(s, animated, performAction) {
      for(const node of targets(s)) applyNode(s,node,animated,performAction);
    }
    function applyNode(s,node,animated,performAction) {
      const spec = StudioMotion.describe(s.effect);
      if (spec.group === "component") {
        if (performAction && !retained?.has(s.target))
          StudioComponent.send(node.querySelector("iframe"), s.action);
        return;
      }
      if (spec.group === "media") {
        const media = node.querySelector("video,audio");
        if (media && performAction) {
          if (s.pptMediaToggle) {
            if(media.paused) media.play().catch(()=>{}); else media.pause();
          } else if (
            spec.name === "MediaPlay" ||
            spec.name === "MediaPlayFromBookmark"
          ) {
            if (spec.name === "MediaPlayFromBookmark")
              media.currentTime = s.bookmark ?? 0;
            media.play().catch(() => {});
          } else {
            media.pause();
            if (spec.name === "MediaStop") media.currentTime = 0;
          }
        }
        return;
      }
      const frames = StudioMotion.frames(s, box, slide.elements[s.target]);
      const finish = () => {
        if (spec.group === "out") node.style.visibility = "hidden";
        else if (spec.group === "in") node.style.visibility = "visible";
        else {
          for (const [key, value] of Object.entries(frames.at(-1)))
            if (key !== "offset") node.style[key] = value;
        }
      };
      if (spec.group === "in" || spec.group === "out")
        node.style.visibility = "visible";
      if (animated && s.duration && spec.name === "Peek") {
        // Reveal the moving object through its stationary bounds.
        const mask = node.parentElement.animate([{clipPath: "inset(0%)"}, {clipPath: "inset(0%)"}],
          {duration: s.duration * 1000});
        running.push(mask);
      }
      if (animated && s.duration && s.unit && !s.pptParagraph) {
        const stop = studioTextMotion(
          node,
          slide.elements[s.target],
          s,
          spec,
          frames,
          finish,
        );
        if (stop) {
          textRuns.push(stop);
          return;
        }
      }
      if (!animated || !s.duration || spec.name === "Appear") {
        finish();
        return;
      }
      if (spec.name === "NumberReveal") {
        const obj = slide.elements[s.target],
          match = obj.text.trim().match(/^([+-]?\d+(?:\.\d+)?)(%?)$/);
        if (match) {
          const label = el("span", "number-reveal"),
            start = performance.now();
          label.style.cssText =
            "position:absolute;inset:0;background:" +
            slide.background +
            ";color:" +
            obj.color +
            ";font-size:" +
            obj.size +
            "px";
          node.append(label);
          const decimals = (match[1].split(".")[1] || "").length;
          const frame = () => {
            const t = Math.min(
              1,
              (performance.now() - start) / (s.duration * 1000),
            );
            label.textContent =
              (Number(match[1]) * t).toFixed(decimals) + match[2];
            if (t < 1 && label.isConnected)
              rafs.push(requestAnimationFrame(frame));
            else label.remove();
          };
          frame();
        }
      }
      const animation = node.animate(frames, {
        duration: s.duration * 1000,
        easing: spec.group === "path" || StudioMotion.nativeParameters(s) ? "linear" : "ease-out",
      });
      running.push(animation);
      animation.onfinish = finish;
    }
    const rafs = [];
    for (let i = 0; i <= stepIndex && i < sequence.length; i++) {
      for (const s of sequence[i]) {
        if (i === stepIndex && !instant) {
          if (!s.time && s.effect==="component" && slide.elements[s.target].playbackMode)
            apply(s,true,true);
          else timers.push(setTimeout(() => apply(s, true, true), s.time * 1000));
        }
        else apply(s, false, replayActions);
      }
    }
    const cancelAnimations = () => {
      timers.forEach(clearTimeout);
      textRuns.forEach((stop) => stop());
      rafs.forEach(cancelAnimationFrame);
      running.forEach((a) => {
        a.onfinish = null;
        a.cancel();
      });
    };
    cancelAnimations.triggerGroup = (group, instant) => {
      for (const s of group) {
        if (instant) apply(s,false,false);
        else timers.push(setTimeout(()=>apply(s,true,true),s.time*1000));
      }
    };
    return cancelAnimations;
  }
  function fit(canvas, holder, deck) {
    if (canvas.classList.contains("adaptive-web-page") && holder.clientWidth && holder.clientHeight) {
      const scale = holder.clientWidth / deck.width;
      canvas.style.height = holder.clientHeight / scale + "px";
      canvas.style.transform = "scale(" + scale + ")";
      const frame = canvas.querySelector(":scope > .web-page-frame");
      frame.style.width = holder.clientWidth+"px";
      frame.style.height = holder.clientHeight+"px";
      frame.style.transform = "scale(" + (1/scale) + ")";
      return scale;
    }
    const scale = Math.min(
      holder.clientWidth / deck.width,
      holder.clientHeight / deck.height,
    );
    canvas.style.transform = "scale(" + scale + ")";
    return scale;
  }
  function play(deck, assetURL, stage, controls, opts = {}) {
    let lastSlide = null;
    let page = Math.max(0, Math.min(deck.order.length - 1, opts.page || 0)),
      step = opts.step || 0,
      cancel = () => {};
    stage.classList.add("show-stage");
    controls.classList.add("show-controls");
    let canvas = el("div"),
      underlay = null,
      transitionAnimation = null,
      finishMorph = null;
    const status = el("span"),
      notes = el("aside", "speaker-notes");
    notes.hidden = true;
    stage.replaceChildren(canvas, notes);
    function finishTransition() {
      finishMorph?.();
      if (transitionAnimation?.playState === "running") transitionAnimation.finish();
    }
    const ink = createPresenterInk(deck, finishTransition);
    function button(label, action) {
      const b = el("button");
      b.textContent = label;
      b.onclick = action;
      return b;
    }
    const manual = new Set(), saved = new Map();
    // Session-only LRU by page. Bound total retained JSON as well as each payload.
    let savedUnits = 0;
    function saveState(id, value, size) {
      const pageMap = saved.get(page) || new Map();
      saved.delete(page);
      savedUnits -= pageMap.get(id)?.size || 0;
      if (value===null) pageMap.delete(id);
      else {
        pageMap.set(id,{value,manual:manual.has(id),size});
        savedUnits += size;
      }
      if (pageMap.size) saved.set(page,pageMap);
      while (savedUnits > 2*1024*1024 || saved.size>128) {
        const [oldPage, items]=saved.entries().next().value;
        for (const item of items.values()) savedUnits -= item.size;
        saved.delete(oldPage);
      }
    }
    const active = () => timeline(current(), manual, true);
    function nextIndex() {
      return active().findIndex((g,i) => i > step && g.length);
    }
    function next() {
      const index = nextIndex();
      if (index >= 0) {
        step = index;
        draw(false);
      } else if (page < deck.order.length - 1) {
        page++;
        step = 0;
        draw(true);
      }
    }
    function previous() {
      const blocks = active();
      if (step > 0 && blocks.some((g,i)=>i>0 && i<=step && g.length)) {
        const rewind = new Set((blocks[step] || []).filter(s=>s.effect==="component").map(s=>s.target));
        for (const group of triggered.values()) for (const s of group)
          if (s.effect==="component") rewind.add(s.target);
        do { step--; } while (step > 0 && !blocks[step]?.length);
        draw(false, true, rewind);
      } else if (page > 0) {
        page--;
        step = groups(current().steps).length - 1;
        draw(true, true);
      }
    }
    const current = () => deck.slides[deck.order[page]];
    const triggered = new Map(), triggerPositions = new Map();
    let advanceTimer,advanceAt=0,remaining=null;
    function scheduleAdvance(delay) {
      advanceAt=performance.now()+delay;
      advanceTimer=setTimeout(()=>{
        advanceAt=0;
        if(!deciding && !boards.active)goToPage(page+1);
      },delay);
    }
    function draw(change, instant = false, rewind = null) {
      const retained = new Set();
      if (change || instant) ink.end();
      cancel();
      if (change || instant) {triggered.clear();triggerPositions.clear();}
      if (change) {
        manual.clear();
        for (const [id, item] of saved.get(page) || []) if (item.manual) manual.add(id);
        finishMorph?.();
        finishMorph = null;
        transitionAnimation?.cancel();
        underlay?.remove();
        underlay = null;
        if (
          canvas.childElementCount &&
          current().transition !== "none" &&
          current().transitionDuration !== 0
        ) {
          const old = canvas;
          for (const media of old.querySelectorAll("iframe,video,audio")) {
            if (media.tagName === "VIDEO" && media.poster) {
              const poster = el("img");
              poster.src = media.poster;
              media.replaceWith(poster);
            } else media.remove();
          }
          underlay = el("div", "transition-underlay");
          underlay.inert = true;
          underlay.setAttribute("aria-hidden", "true");
          stage.insertBefore(underlay, old);
          const shadow = underlay.attachShadow({ mode: "open" }),
            style = el("style");
          const sheet = [...document.styleSheets].find(
            (s) =>
              s.href?.endsWith("/player.css") ||
              (!s.href && s.ownerNode.textContent.includes(".slide-canvas")),
          );
          if (sheet)
            style.textContent = [...sheet.cssRules]
              .map((r) => r.cssText)
              .join("\n");
          shadow.append(style, old);
          canvas = el("div");
          stage.insertBefore(canvas, notes);
        }
      }
      if (change) mount(canvas, deck, current(), assetURL, true, true, false,
        opts.deckId?{deck:opts.deckId,page:deck.order[page]}:null, saved.get(page));
      else if (instant) {
        // Detaching even briefly reloads an iframe. Leave autonomous scenes
        // attached, rebuilding only layers whose animation must be replayed.
        for (const old of [...canvas.querySelectorAll(":scope > [data-object]")]) {
          const id=old.dataset.object, obj=current().elements[id];
          if (obj.type==="component" && (["interactive","auto"].includes(obj.playbackMode) ||
              (obj.playbackMode==="hybrid" && manual.has(id)))) continue;
          // Undoing a caption must not restart an unrelated local clip.
          if (obj.type==="component" && rewind && !rewind.has(id) &&
              ((obj.playbackMode==="step" && obj.localPlayback) || obj.playbackMode==="hybrid")) {
            retained.add(id);
            continue;
          }
          const box=renderObject(obj,assetURL,true,true);
          box.dataset.object=id;
          old.replaceWith(box);
        }
      }
      const blocks=active();
      step=Math.min(step,blocks.length-1);
      while (step>0 && !blocks[step].length) step--;
      const scale = fit(canvas, stage, deck);
      if (change || instant) ink.mount(canvas, deck.order[page], scale);
      notes.textContent = current().notes || current().title;
      cancel = animate(canvas, current(), step, instant, instant, blocks, retained);
      for(const group of triggered.values()) cancel.triggerGroup(group,true);
      status.textContent =
        page + 1 + " / " + deck.order.length + "　·　步骤 " + blocks.slice(1,step+1).filter(g=>g.length).length;
      if (change && current().transition !== "none") {
        const frames = StudioMotion.transition(current().transition, {
          w: deck.width,
          h: deck.height,
        });
        if (underlay && current().transition.startsWith("page-Morph")) {
          finishMorph = StudioMorph(
            underlay.shadowRoot.querySelector(".slide-canvas"),
            canvas,
            lastSlide,
            current(),
            current().transition,
          );
        }
        const base = canvas.style.transform;
        const fitted = frames.map(
          ({ transform, translate, scale, ...rest }) => {
            const move =
              translate && translate !== "none"
                ? " translate(" + translate.trim().split(/\s+/).join(",") + ")"
                : "";
            const grow =
              scale && scale !== "none" ? " scale(" + scale + ")" : "";
            const extra =
              transform && transform !== "none" ? " " + transform : "";
            return { ...rest, transform: base + move + grow + extra };
          },
        );
        const duration = 1000 * (current().transitionDuration ?? 0.3),
          back = underlay;
        if (back && /push/i.test(current().transition) && frames[0].translate) {
          const delta = frames[0].translate
            .split(" ")
            .map((v) => -parseFloat(v) * parseFloat(base.slice(6)) + "px")
            .join(" ");
          back.animate([{ translate: "0px 0px" }, { translate: delta }], {
            duration,
            fill: "forwards",
          });
        }
        transitionAnimation = canvas.animate(fitted, { duration });
        transitionAnimation.onfinish = () => {
          back?.remove();
          if (underlay === back) underlay = null;
        };
      }
      lastSlide = current();
      clearTimeout(advanceTimer);
      advanceAt=0;
      const ms=current().pptAdvanceMs;
      if (!manual.size && Number.isFinite(ms) && ms>=0 && page+1<deck.order.length && !blocks.slice(step+1).some(g=>g.length)) {
        const tail=Math.max(0,...blocks[step].map(s=>(s.time+s.duration)*1000));
        scheduleAdvance(Math.max(ms,instant?0:tail));
      }
    }
    let deciding = false;
    const requestExit = (leave = opts.close) => {
      if (deciding || !leave) return;
      const boardChanges = boards.edits();
      const edits = [...boardChanges, ...ink.edits()];
      if (!edits.length) { leave(); return; }
      const request = Array.from(crypto.getRandomValues(new Uint32Array(4)), n=>n.toString(16).padStart(8,"0")).join("");
      deciding = true;
      const dialog = el("dialog","ink-exit"), question = el("p");
      question.textContent = boardChanges.length
        ? opts.boardQuestion || "将黑板、笔迹和当前文稿的修改一起保存到同一份 HTMLPPT 文件吗？"
        : opts.inkQuestion || "保存本次放映的笔迹更改吗？";
      dialog.setAttribute("aria-label","保存笔迹");
      let saving = false;
      const dismiss = () => { dialog.close(); dialog.remove(); deciding = false; };
      const yes = button("是，保存", async () => {
        if (saving) return;
        saving = true;
        for (const b of dialog.querySelectorAll("button")) b.disabled = true;
        try { await opts.saveInk(edits, request); }
        catch (error) {
          question.textContent = "未能保存：" + error.message;
          saving = false;
          for (const b of dialog.querySelectorAll("button")) b.disabled = false;
          return;
        }
        dismiss(); leave();
      });
      dialog.oncancel = e => { e.preventDefault(); if (!saving) dismiss(); };
      dialog.append(question, yes, button("否，不保存", () => { dismiss(); leave(); }), button("继续放映", dismiss));
      stage.parentElement.append(dialog);
      dialog.showModal();
      yes.focus();
    };
    function goToPage(index) {
      if (index < 0 || index >= deck.order.length || (index === page && step === 0)) return;
      page = index;
      step = 0;
      draw(true);
    }
    function navigateKey(key) {
      if (boards.active) {
        boards.move(["ArrowUp","ArrowLeft","PageUp","MediaTrackPrevious"].includes(key)?-1:1);
        return;
      }
      switch (key) {
        case "ArrowLeft": case "PageUp": case "MediaTrackPrevious": previous(); break;
        case "ArrowRight": case "PageDown": case "MediaTrackNext": next(); break;
        case "ArrowUp": goToPage(page - 1); break;
        case "ArrowDown": goToPage(page + 1); break;
      }
    }
    const key = (e) => {
      if (deciding || menu.visible) return;
      if (e.key === "Escape" && opts.close) {
        e.preventDefault();
        requestExit();
        return;
      }
      const command = slideNavigationKey(e);
      if (command) {
        e.preventDefault();
        if (!e.repeat) navigateKey(command);
      } else if (e.key === " " && !e.defaultPrevented && !e.isComposing &&
                 !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey &&
                 !(e.target instanceof Element && (e.target.isContentEditable ||
                   e.target.closest("input,textarea,select,button,audio,video,[role=button],[role=textbox]")))) {
        e.preventDefault();
        if(!e.repeat)navigateKey("ArrowRight");
      }
    };
    const lens = presenterLens(stage, button, () => ink.deactivate());
    ink.tools.addEventListener("click", () => { if (ink.enabled) lens.close(); });
    const menu = presenterMenu(stage, deck, () => page, goToPage, () => requestExit(opts.close || dispose), button);
    function openMenu(x, y) {
      if (deciding || boards.active) return;
      ink.end();
      ink.closeSettings();
      menu.open(x, y);
    }
    function contextMenu(event) {
      event.preventDefault();
      openMenu(event.clientX, event.clientY);
    }
    const screenshot = button("保存截图", async () => {
      if (deciding) return;
      deciding = true;
      const onBoard=boards.active;
      const target=onBoard?boards.canvas:canvas;
      const currentInk=onBoard?boards.ink:ink;
      currentInk.end();
      currentInk.closeSettings();
      finishTransition();
      stage.inert = true;
      stage.classList.add("capturing-slide");
      controls.classList.add("capturing-slide");
      const clean = () => {
        stage.classList.remove("capturing-slide");
        controls.classList.remove("capturing-slide");
      };
      try {
        if (opts.screenshot) {
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          await opts.screenshot(target, onBoard?boards.number:page+1, onBoard);
        } else if (onBoard) {
          const blob=await boards.ink.whitePNG();
          clean();
          await saveSlidePNG(stage.parentElement,blob,deck.title+"-黑板",boards.number);
        } else {
          const blob = await captureSlideTab(canvas);
          clean();
          await saveSlidePNG(stage.parentElement, blob, deck.title, page + 1);
        }
      } catch (error) {
        clean();
        if (error.name !== "AbortError") {
          await saveSlidePNG(stage.parentElement, null, "", 0, error.message);
        }
      } finally {
        clean();
        stage.inert = false;
        deciding = false;
        screenshot.focus({preventScroll:true});
      }
    });
    const fullscreen=button("全屏", opts.fullscreen || (() => stage.parentElement.requestFullscreen?.().catch(() => {})));
    const exit=opts.close ? button("退出", () => requestExit()) : null;
    controls.replaceChildren(
      button("‹ 上一步", previous),
      status,
      button("下一步 ›", next),
      ink.tools,
      lens.tools,
      screenshot,
      button("备注", () => {
        notes.hidden = !notes.hidden;
      }),
      fullscreen,
    );
    if (exit) controls.append(exit);
    const toggle = button("", () =>
      setControlsCollapsed(!controls.classList.contains("controls-collapsed")),
    );
    toggle.type = "button";
    toggle.className = "controls-toggle";
    function setControlsCollapsed(collapsed) {
      if (collapsed) (boards.active ? boards.ink : ink).closeSettings();
      controls.classList.toggle("controls-collapsed", collapsed);
      const label = collapsed ? "展开放映控制" : "收起放映控制";
      toggle.setAttribute("aria-expanded", String(!collapsed));
      toggle.setAttribute("aria-label", label);
      toggle.title = label;
    }
    controls.append(toggle);
    const slideTools=[...controls.children];
    let slideCollapsed=true;
    // An already open pre-update desktop host can still serve its old list of scripts.
    const boards=typeof createPresentationBoards==="function"
      ? createPresentationBoards(deck,stage,changeBoardMode,()=>deciding)
      : {active:false,dirty:false,edits:()=>[],resize(){},dispose(){}};
    setControlsCollapsed(true);
    function changeBoardMode(enter) {
      if (deciding || boards.active===enter) return;
      menu.close();
      if (enter) {
        ink.end();
        ink.closeSettings();
        lens.close();
        finishTransition();
        slideCollapsed=controls.classList.contains("controls-collapsed");
        if(advanceAt){
          remaining=Math.max(0,advanceAt-performance.now());
          clearTimeout(advanceTimer);
          advanceAt=0;
        }
        controls.replaceChildren(boards.status,boards.ink.tools,screenshot,fullscreen,...(exit?[exit]:[]),toggle);
      } else {
        controls.replaceChildren(...slideTools);
        if(remaining!==null){scheduleAdvance(remaining);remaining=null;}
      }
      canvas.inert=enter;
      boards.setActive(enter);
      setControlsCollapsed(enter?false:slideCollapsed);
    }

    // Treat the momentum events from a continuous scroll as one navigation.
    let lastWheel = -Infinity,
      direction = 0,
      accumulated = 0,
      handled = false;
    function navigateByWheel(delta) {
      const now = performance.now(),
        sign = Math.sign(delta);
      if (now - lastWheel > 180 || direction !== sign) {
        accumulated = 0;
        handled = false;
      }
      lastWheel = now;
      direction = sign;
      accumulated += Math.abs(delta);
      if (handled || accumulated < 24) return;
      handled = true;
      if (sign > 0) next();
      else previous();
    }
    function wheel(event) {
      if (boards.active) return;
      if (menu.visible || deciding || ink.enabled || ink.tools.contains(event.target) ||
          event.target.closest(".slide-lens, .lens-tools")) return;
      const delta = slideWheelDelta(event);
      if (!delta) return;
      event.preventDefault();
      navigateByWheel(delta);
    }
    function componentMessage(event) {
      const data = event.data;
      if (deciding || boards.active || !["studio-wheel","studio-contextmenu","studio-web-exit","studio-arrow","studio-manual","studio-state"].includes(data?.type)) return;
      const frame = [...canvas.querySelectorAll("iframe.component-frame, iframe.web-page-frame")].find(f => f.contentWindow === event.source);
      if (!frame) return;
      if (data.type === "studio-manual" || data.type === "studio-state") {
        const id=frame.closest("[data-object]")?.dataset.object, obj=current().elements[id];
        if (!id || obj?.type!=="component" || !["interactive","hybrid"].includes(obj.playbackMode)) return;
        if (data.type === "studio-manual") {
          if (!StudioComponent.takeControl(frame)) return;
          manual.add(id);
          clearTimeout(advanceTimer);
          advanceAt=0;
          const item=saved.get(page)?.get(id);
          if (item) item.manual=true;
        } else if (obj.rememberState && typeof data.state==="string" && data.state.length<=16384) {
          let value;
          try { value=JSON.parse(data.state); } catch { return; }
          saveState(id,value,data.state.length);
        }
        return;
      }
      if (data.type === "studio-arrow") {
        if (!menu.visible && document.activeElement === frame) navigateKey(data.key);
        return;
      }
      if (data.type === "studio-web-exit" && frame.classList.contains("web-page-frame")) { requestExit(); return; }
      if (data.type === "studio-contextmenu" && Number.isFinite(data.x) && Number.isFinite(data.y)) {
        const rect = frame.getBoundingClientRect();
        openMenu(rect.left + rect.width*Math.min(1,Math.max(0,data.x)), rect.top + rect.height*Math.min(1,Math.max(0,data.y)));
      } else if (data.type === "studio-wheel" && !ink.enabled && !menu.visible && Number.isFinite(data.delta))
        navigateByWheel(data.delta);
    }
    const click = (e) => {
      if (deciding || ink.enabled || boards.active || e.target.closest(".board-pane,.board-tab,iframe.component-frame")) return;
      const source=e.target.closest("[data-object]")?.dataset.object;
      if (source && !e.target.closest("audio,video,button")) {
        const actions=current().steps.filter(s=>s.pptTrigger===source);
        if(actions.length) {
          const blocks=groups(actions.map(s=>({...s,pptTrigger:null})),s=>enabled(current(),s,manual)).filter(g=>g.length);
          if (!blocks.length) {
            if (current().pptAdvanceClick!==false || nextIndex()>=0) next();
            return;
          }
          const index=(triggerPositions.get(source)||0)%blocks.length, group=blocks[index], key=source+":"+index;
          triggerPositions.set(source,(index+1)%blocks.length);
          triggered.delete(key);triggered.set(key,group);
          cancel.triggerGroup(group,false);return;
        }
      }
      if (!e.target.closest("audio,video,button,.speaker-notes") &&
          (current().pptAdvanceClick!==false || nextIndex()>=0)) next();
    };
    stage.addEventListener("click", click);
    function localPlayback(event) {
      if (!canvas.contains(event.target)) return;
      clearTimeout(advanceTimer);
      advanceAt = 0;
      remaining = null;
    }
    stage.addEventListener("studio-local-playback", localPlayback);
    stage.addEventListener("contextmenu", contextMenu);
    controls.addEventListener("contextmenu", contextMenu);
    controls.addEventListener("pointerdown", menu.close);
    const beforeUnload = e => {
      if (ink.dirty || boards.dirty) { e.preventDefault(); e.returnValue = ""; }
    };
    if (!window.chrome?.webview) window.addEventListener("beforeunload",beforeUnload);
    stage.addEventListener("wheel", wheel, { passive: false });
    controls.addEventListener("wheel", wheel, { passive: false });
    window.addEventListener("message", componentMessage);
    document.addEventListener("keydown", key);
    const ro = new ResizeObserver(() => {
      const before = canvas.style.transform;
      const scale = fit(canvas, stage, deck);
      if (before !== canvas.style.transform) finishTransition();
      ink.resize(scale);
      boards.resize();
      lens.resize();
      menu.close();
    });
    ro.observe(stage);
    // The toolbar grows by whole rows when the window narrows or lens controls open.
    const barObserver = new ResizeObserver(() => {
      const reserved = controls.offsetHeight + 18;
      notes.style.bottom = reserved + "px";
      controls.style.setProperty("--bar-space", reserved + "px");
    });
    barObserver.observe(controls);
    draw(true);
    const dispose = () => {
      manual.clear();
      saved.clear();
      clearTimeout(advanceTimer);
      ink.end();
      boards.dispose();
      stage.classList.remove("board-active");
      cancel();
      ro.disconnect();
      barObserver.disconnect();
      controls.style.removeProperty("--bar-space");
      transitionAnimation?.cancel();
      underlay?.remove();
      document.removeEventListener("keydown", key);
      stage.removeEventListener("click", click);
      stage.removeEventListener("studio-local-playback", localPlayback);
      stage.removeEventListener("wheel", wheel);
      controls.removeEventListener("wheel", wheel);
      stage.removeEventListener("contextmenu", contextMenu);
      controls.removeEventListener("contextmenu", contextMenu);
      controls.removeEventListener("pointerdown", menu.close);
      window.removeEventListener("message", componentMessage);
      window.removeEventListener("beforeunload",beforeUnload);
      controls.classList.remove("controls-collapsed");
      stage.replaceChildren();
      controls.replaceChildren();
    };
    dispose.requestExit = () => menu.visible ? menu.close() : requestExit();
    return dispose;
  }
  function playOffline() {
    const data = document.querySelector("#classpage-data"), pack = JSON.parse(data.textContent);
    const stage = document.querySelector("#stage"), controls = document.querySelector("#controls");
    document.title = pack.deck.title;
    let dispose;
    function start() {
      dispose = play(pack.deck, id=>pack.assets[id],stage,controls,{
        inkQuestion:"保存笔迹并下载一份带批注的 HTML 幻灯片吗？",
        boardQuestion:"将幻灯片、黑板和笔迹合并下载为一份 HTMLPPT 文件吗？",
        saveInk(edits) {
          const updated = {...pack, deck:structuredClone(pack.deck)};
          for (const edit of edits) {
            const parent = edit.path.slice(0,-1).reduce((o,k)=>o[k],updated.deck);
            const key = edit.path.at(-1);
            if (edit.remove) delete parent[key];
            else parent[key] = edit.value;
          }
          const doc = document.documentElement.cloneNode(true);
          for (const selector of ["#stage","#controls"]) {
            const node = doc.querySelector(selector);
            node.replaceChildren(); node.removeAttribute("class");
          }
          doc.querySelectorAll("dialog.ink-exit").forEach(el=>el.remove());
          const payload = JSON.stringify(updated).replace(/</g,"\\u003c");
          doc.querySelector("#classpage-data").textContent = payload;
          const url = URL.createObjectURL(new Blob(["<!doctype html>",doc.outerHTML],{type:"text/html;charset=utf-8"}));
          const a = document.createElement("a");
          const boardsChanged=edits.some(e=>e.path[0]==="boards");
          a.href = url; a.download = (document.title || "幻灯片") + (boardsChanged?".htmlppt":"-批注.html"); a.click();
          setTimeout(()=>URL.revokeObjectURL(url),60000);
          pack.deck = updated.deck;
        },
        close() {
          dispose(); dispose = null;
          const again = el("button"); again.textContent = "重新放映"; again.onclick = start;
          controls.append(again);
        },
      });
    }
    start();
  }
  return { styleCanvas, mount, renderObject, groups, timeline, enabled, animate, fit, play, playOffline };
})();
