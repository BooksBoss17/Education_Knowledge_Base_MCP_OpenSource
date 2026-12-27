// Geometry stays in the original stroke coordinate system, including old eraser masks.
function inkMatrix(o) {
  const [x,y,w,h] = o.ink.view;
  return new DOMMatrix().translate(o.x + o.w/2, o.y + o.h/2).rotate(o.rotation)
    .scale(o.w/w, o.h/h).translate(-x-w/2, -y-h/2);
}
function traceInk(path, points, from, finish) {
  const i = Math.max(1, from);
  const prev = points[i-1], before = points[Math.max(0,i-2)];
  path.moveTo((prev.x+before.x)/2, (prev.y+before.y)/2);
  for (let j=i; j<points.length; j++) {
    const a=points[j-1], b=points[j];
    path.quadraticCurveTo(a.x,a.y,(a.x+b.x)/2,(a.y+b.y)/2);
  }
  if (finish) path.lineTo(points.at(-1).x, points.at(-1).y);
}
function inkCanvas(o) {
  const c = document.createElement("canvas");
  const scale = Math.min(2, 2048/Math.max(o.w,o.h));
  c.width = Math.max(1,Math.ceil(o.w*scale));
  c.height = Math.max(1,Math.ceil(o.h*scale));
  const g = c.getContext("2d");
  const [x,y,w,h] = o.ink.view;
  g.scale(c.width/w,c.height/h);
  g.translate(-x,-y);
  g.lineCap = g.lineJoin = "round";
  function line(points, width) {
    g.lineWidth = width;
    g.beginPath();
    g.arc(points[0].x,points[0].y,width/2,0,2*Math.PI);
    g.fill();
    g.beginPath();
    traceInk(g,points,0,true);
    g.stroke();
  }
  g.fillStyle = g.strokeStyle = o.color;
  line(o.ink.points,o.size);
  g.globalCompositeOperation = "destination-out";
  for (const mask of o.ink.masks) {
    g.save();
    g.transform(...mask.matrix);
    line(mask.points,mask.width);
    g.restore();
  }
  return c;
}

function createInkClearSlider(clearPage) {
  const track = document.createElement("div");
  track.className = "ink-clear-track";
  const hint = document.createElement("span"), slider = document.createElement("input");
  Object.assign(slider, { type: "range", min: 0, max: 100, step: 1, value: 100 });
  slider.setAttribute("aria-label", "向左滑到底清除本页笔迹");
  track.append(hint, slider);
  let pointer = null;
  function reset() {
    const id = pointer;
    pointer = null;
    if (id !== null && track.hasPointerCapture(id)) track.releasePointerCapture(id);
    slider.value = "100";
    slider.setAttribute("aria-valuetext", "起点");
  }
  function setAvailable(available) {
    reset();
    slider.disabled = !available;
    hint.textContent = available ? "向左滑动，清除本页笔迹" : "本页无笔迹";
  }
  function setPosition(value) {
    slider.value = String(value);
    slider.setAttribute("aria-valuetext", `已向左滑动 ${100 - slider.valueAsNumber}%`);
    if (slider.valueAsNumber === 0) clearPage();
  }
  // Start only on the right-hand handle. Tapping the far end cannot clear a page.
  track.onpointerdown = e => {
    if (slider.disabled || pointer !== null || !e.isPrimary || e.button !== 0) return;
    const rect = slider.getBoundingClientRect();
    if (e.clientX < rect.right - rect.height) return;
    e.preventDefault();
    reset();
    pointer = e.pointerId;
    track.setPointerCapture(pointer);
    slider.focus({preventScroll:true});
  };
  function move(e) {
    if (pointer !== e.pointerId) return;
    const rect = slider.getBoundingClientRect();
    if (e.clientY < rect.top - rect.height || e.clientY > rect.bottom + rect.height) { reset(); return; }
    const ratio = (e.clientX - rect.left - rect.height / 2) / Math.max(1, rect.width - rect.height);
    setPosition(Math.ceil(Math.min(1, Math.max(0, ratio)) * 100));
  }
  track.onpointermove = move;
  track.onpointerup = e => {
    if (pointer === e.pointerId) { move(e); reset(); }
  };
  track.onpointercancel = track.onlostpointercapture = e => {
    if (pointer === e.pointerId) reset();
  };
  slider.oninput = () => setPosition(slider.valueAsNumber);
  slider.onblur = reset;
  return { track, setAvailable };
}

function createPresenterInk(deck, finishTransition, initialColor = "#ff5555") {
  const layer = document.createElement("canvas");
  layer.className = "presenter-ink";
  layer.setAttribute("aria-label", "放映批注");
  const ctx = layer.getContext("2d");
  const pages = new Map();
  const touched = new Set();
  let parentCanvas, logicalHeight = deck.height;
  let page, mode = "", color = initialColor, width = 4, active = null, frame = 0;
  let eraseMode = "pixel", eraseWidth = 20;
  const ring = document.createElement("div");
  ring.className = "ink-erase-ring";
  ring.hidden = true;
  ring.setAttribute("aria-hidden", "true");
  const probe = document.createElement("canvas");
  const probeCtx = probe.getContext("2d", { willReadFrequently: true });
  let surfaceWidth = 0, surfaceHeight = 0;

  function style(stroke, target) {
    target.globalCompositeOperation = stroke.erase ? "destination-out" : "source-over";
    target.fillStyle = target.strokeStyle = stroke.color;
    target.lineWidth = stroke.width;
    target.lineCap = target.lineJoin = "round";
  }

  function paint(stroke, from, finish, target = ctx) {
    if (stroke.obj) {
      const o = stroke.obj;
      target.save();
      target.globalCompositeOperation = "source-over";
      target.translate(o.x+o.w/2,o.y+o.h/2);
      target.rotate(o.rotation*Math.PI/180);
      target.drawImage(stroke.bitmap ??= inkCanvas(o), -o.w/2,-o.h/2,o.w,o.h);
      target.restore();
      return;
    }
    style(stroke, target);
    if (from === 0) {
      const first = stroke.points[0];
      target.beginPath();
      target.arc(first.x, first.y, stroke.width / 2, 0, 2 * Math.PI);
      target.fill();
      if (finish) {
        if (!stroke.path) {
          stroke.path = new Path2D();
          traceInk(stroke.path, stroke.points, 0, true);
        }
        target.stroke(stroke.path);
        return;
      }
    }
    target.beginPath();
    traceInk(target, stroke.points, from, finish);
    target.stroke();
  }

  function bounds(points, radius) {
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (const p of points) {
      left = Math.min(left, p.x - radius); right = Math.max(right, p.x + radius);
      top = Math.min(top, p.y - radius); bottom = Math.max(bottom, p.y + radius);
    }
    return {left, top, right, bottom};
  }
  function overlaps(a, b) {
    return a.left <= b.right && a.right >= b.left && a.top <= b.bottom && a.bottom >= b.top;
  }

  // Test the swept disk against ink remaining after later pixel erasures.
  // Read only the overlapping portion, on a separate canvas from live writing.
  function eraseStrokes(points) {
    const strokes = pages.get(page);
    if (!strokes?.length) return;
    const area = bounds(points, eraseWidth / 2);
    const sweep = new Path2D();
    sweep.moveTo(points[0].x, points[0].y);
    for (const p of points) sweep.lineTo(p.x, p.y);
    const masks = [], hits = new Set();
    const sx = layer.width / deck.width, sy = layer.height / logicalHeight;
    for (let i = strokes.length - 1; i >= 0; i--) {
      const stroke = strokes[i];
      stroke.bounds ??= bounds(stroke.points, stroke.width / 2);
      if (!overlaps(area, stroke.bounds)) continue;
      if (stroke.erase) { masks.push(stroke); continue; }
      const box = stroke.bounds;
      const x = Math.max(0, Math.floor(Math.max(box.left, area.left) * sx));
      const y = Math.max(0, Math.floor(Math.max(box.top, area.top) * sy));
      const w = Math.min(layer.width, Math.ceil(Math.min(box.right, area.right) * sx)) - x;
      const h = Math.min(layer.height, Math.ceil(Math.min(box.bottom, area.bottom) * sy)) - y;
      if (w <= 0 || h <= 0) continue;
      if (probe.width !== w) probe.width = w;
      if (probe.height !== h) probe.height = h;
      probeCtx.resetTransform();
      probeCtx.clearRect(0, 0, w, h);
      probeCtx.setTransform(sx, 0, 0, sy, -x, -y);
      paint(stroke, 0, true, probeCtx);
      for (const mask of masks) if (overlaps(box, mask.bounds)) paint(mask, 0, true, probeCtx);
      probeCtx.globalCompositeOperation = "destination-in";
      probeCtx.lineWidth = eraseWidth;
      if (points.length === 1) {
        probeCtx.beginPath();
        probeCtx.arc(points[0].x, points[0].y, eraseWidth / 2, 0, 2 * Math.PI);
        probeCtx.fill();
      } else probeCtx.stroke(sweep);
      const rgba = probeCtx.getImageData(0, 0, w, h).data;
      for (let j = 3; j < rgba.length; j += 4) {
        if (rgba[j]) { hits.add(stroke); break; }
      }
    }
    if (hits.size) {
      touched.add(page);
      for (const hit of hits) if (hit.obj) parentCanvas.querySelector('[data-object="'+hit.id+'"]').hidden = true;
      const remaining = strokes.filter(s => !hits.has(s));
      if (remaining.some(s => !s.erase)) pages.set(page, remaining);
      else pages.delete(page);
      repaint();
    }
  }

  function flush(finish = false) {
    cancelAnimationFrame(frame);
    frame = 0;
    if (!active) return;
    if (active.sweep) {
      eraseStrokes(active.sweep);
      active.sweep = active.sweep.slice(-1);
      return;
    }
    paint(active.stroke, active.painted, finish);
    if (active.stroke.erase) {
      const segment = bounds(active.stroke.points.slice(Math.max(0,active.painted-2)), active.stroke.width/2);
      for (const s of pages.get(page) || []) if (s.obj && overlaps(s.bounds,segment))
        maskMounted(s,active.stroke,active.painted,finish);
    }
    active.painted = active.stroke.points.length;
  }

  function end() {
    if (!active) return;
    flush(true);
    const id = active.id;
    active = null;
    if (layer.hasPointerCapture(id)) layer.releasePointerCapture(id);
  }

  function resize(scale, changedPage = false) {
    logicalHeight = parentCanvas?.classList.contains("adaptive-web-page") ? parseFloat(parentCanvas.style.height) : deck.height;
    // Bound the GPU surface, including very large decks and high-DPI projectors.
    const ratio = Math.min(scale * window.devicePixelRatio, 4096 / Math.max(deck.width, logicalHeight));
    const w = Math.max(1, Math.round(deck.width * ratio));
    const h = Math.max(1, Math.round(logicalHeight * ratio));
    layer.hidden = !mode && !pages.has(page);
    if (!changedPage && w === surfaceWidth && h === surfaceHeight) return;
    end();
    surfaceWidth = w;
    surfaceHeight = h;
    if (!layer.hidden) repaint();
  }

  function repaint() {
    if (layer.width !== surfaceWidth) layer.width = surfaceWidth;
    if (layer.height !== surfaceHeight) layer.height = surfaceHeight;
    ctx.setTransform(layer.width / deck.width, 0, 0, layer.height / logicalHeight, 0, 0);
    ctx.clearRect(0, 0, deck.width, logicalHeight);
    const saved = [];
    for (const stroke of pages.get(page) || []) {
      if (stroke.obj) {
        const c = mounted(stroke);
        if (c) {
          const g = c.getContext("2d");
          g.resetTransform(); g.clearRect(0,0,c.width,c.height);
          g.globalCompositeOperation = "source-over";
          g.drawImage(stroke.bitmap ??= inkCanvas(stroke.obj),0,0);
          saved.push(stroke);
        }
      } else {
        paint(stroke,0,true);
        if (stroke.erase) for (const s of saved) maskMounted(s,stroke,0,true);
      }
    }
  }
  function mounted(stroke) {
    return parentCanvas?.querySelector('[data-object="'+stroke.id+'"] canvas');
  }
  function maskMounted(stroke,mask,from,finish) {
    const c = mounted(stroke);
    if (!c) return;
    const g = c.getContext("2d"), [x,y,w,h] = stroke.obj.ink.view;
    const transform = new DOMMatrix().scale(c.width/w,c.height/h).translate(-x,-y).multiply(stroke.inverse);
    g.setTransform(transform);
    paint(mask,from,finish,g);
    g.resetTransform();
  }

  function mount(parent, id, scale) {
    end();
    const changed = page !== id;
    if (changed) for (const s of pages.get(page) || []) delete s.bitmap;
    page = id;
    parentCanvas = parent;
    const slide = deck.slides[id];
    if (!pages.has(id) && !touched.has(id)) {
      const saved = [];
      for (const key of slide.order) {
        const obj = slide.elements[key];
        if (obj.type !== "ink") continue;
        const matrix = inkMatrix(obj), [x,y,w,h] = obj.ink.view;
        const corners = [[x,y],[x+w,y],[x+w,y+h],[x,y+h]].map(([x,y])=>matrix.transformPoint({x,y}));
        saved.push({id:key,obj,inverse:matrix.inverse(),bounds:bounds(corners,0)});
      }
      if (saved.length) pages.set(id,saved);
    }
    const retained = new Set((pages.get(id) || []).map(s=>s.id));
    for (const node of parent.querySelectorAll(".ink-object"))
      node.hidden = !retained.has(node.dataset.object);
    ring.hidden = true;
    parent.append(layer, ring);
    resize(scale, changed);
    if (!changed && touched.has(id)) repaint();
    if (changed) updateSettingsButton();
  }

  function sample(e, last = false) {
    const { rect, stroke } = active;
    const scale = rect.width / deck.width;
    const x = (e.clientX - rect.left) / scale;
    const y = (e.clientY - rect.top) * logicalHeight / rect.height;
    if (active.sweep) {
      const prev = active.sweep.at(-1);
      if (prev.x !== x || prev.y !== y) active.sweep.push({x, y});
      return;
    }
    const prev = stroke.points.at(-1);
    const distance = Math.hypot(x - prev.x, y - prev.y) * scale;
    // A stationary contact jitters in display pixels. Preserve small purposeful moves
    // while letting fast strokes follow the tip with a shorter filter time constant.
    if (distance < (active.touch ? 1.25 : 0.65)) return;
    const dt = Math.max(1, Math.min(32, e.timeStamp - active.time));
    const speed = distance / dt;
    const tau = (active.touch ? 12 : 8) / (1 + 3 * speed);
    const weight = last ? 1 : dt / (dt + tau);
    stroke.points.push({ x: prev.x + (x - prev.x) * weight, y: prev.y + (y - prev.y) * weight });
    active.time = e.timeStamp;
  }

  layer.onpointerdown = e => {
    if (!mode || active || !e.isPrimary || e.button !== 0) return;
    e.preventDefault();
    finishTransition();
    panel.hidden = true;
    updateSettingsButton();
    const rect = layer.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const erase = mode === "erase";
    if (erase && !pages.has(page)) return;
    const first = {
      x: (e.clientX - rect.left) * deck.width / rect.width,
      y: (e.clientY - rect.top) * logicalHeight / rect.height,
    };
    active = { id: e.pointerId, touch: e.pointerType === "touch", rect, time: e.timeStamp, painted: 0 };
    if (erase && eraseMode === "stroke") active.sweep = [first];
    else {
      touched.add(page);
      const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), n=>n.toString(16).padStart(8,"0")).join("");
      active.stroke = { id, color, width: erase ? eraseWidth : width, erase, points: [first] };
      if (!pages.has(page)) pages.set(page, []);
      pages.get(page).push(active.stroke);
    }
    layer.setPointerCapture(e.pointerId);
    flush();
  };
  layer.onpointermove = e => {
    if (mode === "erase" && e.isPrimary && e.pointerType !== "touch") {
      ring.hidden = false;
      ring.style.transform = `translate(${e.offsetX}px, ${e.offsetY}px) translate(-50%, -50%)`;
    }
    if (e.pointerId !== active?.id) return;
    const batch = e.getCoalescedEvents?.() || [];
    for (const point of batch) sample(point);
    if (!batch.length || batch.at(-1).timeStamp !== e.timeStamp) sample(e);
    const pending = active.sweep ? active.sweep.length > 1 : active.painted < active.stroke.points.length;
    if (!frame && pending) frame = requestAnimationFrame(() => flush());
  };
  layer.onpointerleave = () => { ring.hidden = true; };
  layer.onpointerup = e => {
    if (e.pointerId !== active?.id) return;
    sample(e, true);
    end();
  };
  layer.onpointercancel = layer.onlostpointercapture = e => {
    if (e.pointerId === active?.id) end();
  };

  const tools = document.createElement("div");
  tools.style.setProperty("--ink-color",color);
  tools.className = "ink-tools";
  function button(label, action) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.onclick = action;
    return b;
  }
  function toggleTool(tool) {
    select(mode === tool ? "" : tool);
  }
  const pointer = button("指针", () => select(""));
  presenterIcon(pointer, "pointer", "指针");
  const pen = button("画笔", () => toggleTool("pen"));
  const erase = button("擦除", () => toggleTool("erase"));
  presenterIcon(pen,"pen","画笔");
  presenterIcon(erase,"erase","擦除");
  function settingsButton(tool, title) {
    const trigger = button("", () => {
      const open = panel.hidden || mode !== tool;
      if (mode !== tool) select(tool);
      panel.hidden = !open;
      updateSettingsButton();
    });
    presenterIcon(trigger,"caret",title);
    return trigger;
  }
  const settings = settingsButton("pen", "画笔设置");
  const eraseSettings = settingsButton("erase", "橡皮擦设置");
  const panel = document.createElement("div");
  panel.className = "ink-settings";
  panel.hidden = true;
  function updateSettingsButton() {
    settings.setAttribute("aria-expanded", String(mode === "pen" && !panel.hidden));
    eraseSettings.setAttribute("aria-expanded", String(mode === "erase" && !panel.hidden));
    clearSlider.setAvailable(mode === "erase" && !panel.hidden &&
      !!pages.get(page)?.some(stroke => !stroke.erase));
  }
  const palette = document.createElement("div");
  palette.className = "ink-palette";
  for (const [name, value] of Object.entries({
    红色: "#ff5555", 黄色: "#ffcb40", 绿色: "#32c58d", 蓝色: "#539aff", 白色: "#ffffff", 黑色: "#202428",
  })) {
    const swatch = button("", () => {
      color = value;
      for (const b of palette.children) b.setAttribute("aria-pressed", String(b === swatch));
      tools.style.setProperty("--ink-color", color);
    });
    swatch.style.setProperty("--swatch", value);
    swatch.setAttribute("aria-label", name);
    swatch.setAttribute("aria-pressed", String(value === color));
    palette.append(swatch);
  }
  function choices(items, change) {
    const group = document.createElement("div");
    group.className = "ink-choices";
    for (const [text, value] of items) {
      const b = button(text, () => change(value));
      b.dataset.value = String(value);
      group.append(b);
    }
    return group;
  }
  function mark(group, value) {
    for (const b of group.children) b.setAttribute("aria-pressed", String(b.dataset.value === String(value)));
  }
  function range(title, min, max, initial, change) {
    const label = document.createElement("label"), slider = document.createElement("input");
    const size = document.createElement("output");
    Object.assign(slider, { type: "range", min, max, value: initial });
    slider.setAttribute("aria-label", title);
    size.value = initial;
    slider.oninput = () => { size.value = slider.value; change(Number(slider.value)); };
    label.append(title, slider, size);
    return { label, slider };
  }
  const presets = choices([["细", 2], ["中", 4], ["粗", 10]], value => {
    penWidth.slider.value = value;
    penWidth.slider.oninput();
  });
  const penWidth = range("粗细", 1, 20, width, value => {
    width = value;
    mark(presets, value);
  });
  presets.classList.add("ink-strokes");
  for (const choice of presets.children) {
    choice.setAttribute("aria-label",choice.textContent);
    choice.textContent="";
    choice.style.setProperty("--sample",Math.min(7,Number(choice.dataset.value))+"px");
  }
  mark(presets, width);
  const modes = choices([["像素擦除", "pixel"], ["按笔画擦除", "stroke"]], value => {
    eraseMode = value;
    mark(modes, value);
  });
  mark(modes, eraseMode);
  function setDiameter(value) {
    eraseWidth = value;
    ring.style.width = ring.style.height = value + "px";
  }
  setDiameter(eraseWidth);
  const diameter = range("擦除直径", 4, 100, eraseWidth, setDiameter);
  const clearSlider = createInkClearSlider(() => {
    end();
    if (!pages.delete(page)) return;
    const slide = deck.slides[page];
    if (slide.order.some(id => slide.elements[id].type === "ink")) touched.add(page);
    else touched.delete(page);
    for (const node of parentCanvas.querySelectorAll(".ink-object")) node.hidden = true;
    ring.hidden = true;
    repaint();
    clearSlider.setAvailable(false);
  });
  const penOptions = document.createElement("div"), eraseOptions = document.createElement("div");
  penOptions.append(palette, presets, penWidth.label);
  eraseOptions.append(modes, diameter.label, clearSlider.track);
  const heading=document.createElement("div");
  heading.className="ink-panel-head";
  const caption=document.createElement("strong");
  const dismiss=presenterIcon(button("",()=>{
    panel.hidden=true;
    updateSettingsButton();
    (mode==="pen"?settings:eraseSettings).focus({preventScroll:true});
  }),"close","关闭笔迹设置");
  heading.append(caption,dismiss);
  panel.append(heading,penOptions,eraseOptions);
  tools.append(pointer, pen, settings, erase, eraseSettings, panel);
  function select(tool) {
    end();
    mode = tool;
    ring.hidden = true;
    caption.textContent = mode === "pen" ? "画笔" : "橡皮擦";
    penOptions.hidden = mode !== "pen";
    eraseOptions.hidden = mode !== "erase";
    const wasHidden = layer.hidden;
    layer.hidden = !tool && !pages.has(page);
    if (tool && wasHidden) repaint();
    layer.dataset.tool = tool;
    pointer.setAttribute("aria-pressed", String(!tool));
    pen.setAttribute("aria-pressed", String(tool === "pen"));
    erase.setAttribute("aria-pressed", String(tool === "erase"));
    panel.hidden = true;
    updateSettingsButton();
  }
  function edits(wholePages = false) {
    end();
    const changes = [];
    const pagesChanged = [];
    for (const key of touched) {
      const slide = deck.slides[key], strokes = pages.get(key) || [];
      const elements = {...slide.elements}, kept = new Set(), added = [];
      for (let i=0; i<strokes.length; i++) {
        const s = strokes[i];
        if (s.erase) continue;
        const box = s.bounds ??= bounds(s.points,s.width/2);
        const view = [box.left,box.top,box.right-box.left,box.bottom-box.top];
        let obj = s.obj || {
          type:"ink", name:"笔迹", text:"", x:view[0], y:view[1], w:view[2], h:view[3],
          size:s.width, rotation:0, color:s.color, fill:"transparent", align:"left", bold:false,
          font:"system-ui", ink:{view,points:s.points,masks:[]},
        };
        const masks = [];
        for (let j=i+1; j<strokes.length; j++) {
          const m = strokes[j];
          if (!m.erase || !overlaps(box, m.bounds ??= bounds(m.points,m.width/2))) continue;
          const t = s.inverse || new DOMMatrix();
          masks.push({width:m.width,points:m.points,matrix:[t.a,t.b,t.c,t.d,t.e,t.f]});
        }
        if (masks.length) {
          const masked = {...obj,ink:{...obj.ink,masks:[...obj.ink.masks,...masks]}};
          const c = inkCanvas(masked);
          const rgba = c.getContext("2d").getImageData(0,0,c.width,c.height).data;
          const old = s.obj ? (s.bitmap ??= inkCanvas(obj)).getContext("2d").getImageData(0,0,c.width,c.height).data : null;
          let visible = false, different = !old;
          for (let n=3; n<rgba.length; n+=4) {
            visible ||= rgba[n] !== 0;
            different ||= old[n] !== rgba[n];
            if (visible && different) break;
          }
          if (!visible) continue;
          if (different) obj = masked;
        }
        elements[s.id] = obj;
        kept.add(s.id);
        if (!s.obj) added.push(s.id);
      }
      const removed = slide.order.filter(id=>slide.elements[id].type === "ink" && !kept.has(id));
      for (const id of removed) delete elements[id];
      if (!removed.length && !added.length && [...kept].every(id=>elements[id] === slide.elements[id])) continue;
      const order = slide.order.filter(id=>!removed.includes(id)).concat(added);
      const steps = slide.steps.filter(step=>!removed.includes(step.target));
      pagesChanged.push({path:["slides",key],value:{...slide,elements,order,steps}});
      if (wholePages) continue;
      // Preserve independent edits on the same page; the store validates the whole batch.
      for (const id of kept) if (elements[id] !== slide.elements[id])
        changes.push({path:["slides",key,"elements",id],value:elements[id]});
      for (const id of removed) changes.push({path:["slides",key,"elements",id],remove:true});
      if (added.length || removed.length) changes.push({path:["slides",key,"order"],value:order});
      if (steps.length !== slide.steps.length) changes.push({path:["slides",key,"steps"],value:steps});
    }
    return wholePages || changes.length > 2000 ? pagesChanged : changes;
  }
  // Render the original ink, including saved strokes and erasures, without capturing the screen.
  function whitePNG() {
    end();
    const copy=document.createElement("canvas");
    const scale=Math.min(4096/Math.max(deck.width,logicalHeight),Math.max(2,surfaceWidth/deck.width));
    copy.width=Math.max(1,Math.round(deck.width*scale));
    copy.height=Math.max(1,Math.round(logicalHeight*scale));
    const g=copy.getContext("2d");
    g.scale(copy.width/deck.width,copy.height/logicalHeight);
    for(const s of pages.get(page)||[])paint(s,0,true,g);
    g.globalCompositeOperation="destination-over";
    g.fillStyle="white";
    g.fillRect(0,0,deck.width,logicalHeight);
    return new Promise((resolve,reject)=>copy.toBlob(blob=>blob?resolve(blob):reject(Error("无法生成黑板截图")),"image/png"));
  }
  select("");
  return { tools, mount, resize, end, edits, select, whitePNG, get dirty() { return touched.size > 0; }, get enabled() { return !!mode; },
    setLensActive(open) {
      if (open) select("");
      pointer.setAttribute("aria-pressed", String(!mode && !open));
    },
    closeSettings() { panel.hidden = true; updateSettingsButton(); } };
}
