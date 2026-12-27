// The player is also bundled into offline presentations. Keep the icons self-contained.
const presenterPaths = {
  prev:"m14.5 5-7 7 7 7", next:"m9.5 5 7 7-7 7",
  pointer:"M4 2.5 20 13l-7 .6 3.7 6.4-3.2 1.8-3.7-6.4L5 20Z",
  pen:"m4 16 12-12a2.8 2.8 0 0 1 4 4L8 20l-5 1 1-5Zm10-10 4 4M4 16l4 4",
  erase:"M8 20 3 15a2 2 0 0 1 0-3l9-9a2 2 0 0 1 3 0l6 6a2 2 0 0 1 0 3l-8 8H8Zm-1-12 9 9m-4 3h9",
  caret:"m6 9 6 6 6-6",
  lens:"M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 5.5 5 5M7.5 10.5h6m-3-3v6",
  smaller:"M8.5 12h7M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  larger:"M8.5 12h7M12 8.5v7M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  camera:"M4 7h3l2-3h6l2 3h3q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V9q0-2 2-2Zm12 6a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  note:"M5 3h14a1 1 0 0 1 1 1v11l-6 6H5q-1 0-1-1V4q0-1 1-1ZM8 8h8m-8 4h5m1 9v-6h6",
  leave:"M10 4H5q-2 0-2 2v12q0 2 2 2h5m-1-8h12m-5-5 5 5-5 5",
  close:"M6 6l12 12M6 18 18 6",
  board:"M3 4h18v13H3zM7 13l3-3 2 2 4-5M8 21h8m-4-4v4",
  step:"m3 8 9-5 9 5-9 5-9-5Zm0 5 9 5 9-5m-18 5 9 5 9-5",
};
function presenterIcon(node, kind, label) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns,"svg"), path = document.createElementNS(ns,"path");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  svg.classList.add("presenter-icon");
  path.setAttribute("d",presenterPaths[kind]);
  svg.append(path);
  if (label) node.setAttribute("aria-label",label);
  node.dataset.icon=kind;
  node.replaceChildren(svg);
  return node;
}

// Validate the tab before sampling its compositor, then crop out the letterbox.
async function captureSlideTab(canvas) {
  const media = navigator.mediaDevices;
  if (!media?.getDisplayMedia || !media.setCaptureHandleConfig)
    throw Error("当前浏览器不支持当前标签页截图，请使用可页桌面版或桌面版 Edge、Chrome。");
  const handle = crypto.randomUUID();
  media.setCaptureHandleConfig({handle, permittedOrigins:["*"]});
  let stream, timeout;
  const video = document.createElement("video");
  video.muted = video.playsInline = true;
  video.style.cssText = "position:fixed;left:0;bottom:0;width:1px;height:1px;pointer-events:none;opacity:0";
  try {
    stream = await media.getDisplayMedia({
      video:{displaySurface:"browser",cursor:"never"}, audio:false, preferCurrentTab:true,
      selfBrowserSurface:"include", monitorTypeSurfaces:"exclude", surfaceSwitching:"exclude",
    });
    const [track] = stream.getVideoTracks();
    const checkTab = () => {
      if (track.getCaptureHandle?.()?.handle !== handle)
        throw Error("请选择正在放映的当前标签页，再保存截图。");
    };
    checkTab();
    document.body.append(video);
    video.srcObject = stream;
    await Promise.race([video.play(), new Promise((_, reject) => {
      timeout = setTimeout(() => reject(Error("未取得放映画面，请重试。")),8000);
    })]);
    checkTab();
    const rect = canvas.getBoundingClientRect(), width = video.videoWidth, height = video.videoHeight;
    const x = Math.round(rect.left * width/innerWidth), y = Math.round(rect.top * height/innerHeight);
    const png = document.createElement("canvas");
    png.width = Math.round(rect.right * width/innerWidth)-x;
    png.height = Math.round(rect.bottom * height/innerHeight)-y;
    png.getContext("2d").drawImage(video,x,y,png.width,png.height,0,0,png.width,png.height);
    return await new Promise((resolve,reject) => png.toBlob(blob =>
      blob ? resolve(blob) : reject(Error("截图编码失败")), "image/png"));
  } finally {
    clearTimeout(timeout);
    stream?.getTracks().forEach(track => track.stop());
    video.srcObject = null;
    video.remove();
    media.setCaptureHandleConfig({});
  }
}

function saveSlidePNG(parent, blob, title, page, error) {
  const dialog = document.createElement("dialog"), text = document.createElement("p");
  dialog.className = "ink-exit";
  dialog.setAttribute("aria-label", "保存截图");
  const name = (title.replace(/[<>:"/\\|?*\u0000-\u001f]/g,"_").slice(0,90) || "幻灯片") + "-第" + page + "页.png";
  text.textContent = error || name;
  const cancel = document.createElement("button");
  cancel.textContent = blob ? "取消" : "确定";
  cancel.onclick = () => dialog.close();
  dialog.append(text);
  if (blob) {
    const save = document.createElement("button");
    save.textContent = window.showSaveFilePicker ? "选择保存位置" : "下载 PNG";
    save.onclick = async () => {
      save.disabled = true;
      try {
        if (window.showSaveFilePicker) {
          const file = await window.showSaveFilePicker({suggestedName:name,types:[{description:"PNG 图片",accept:{"image/png":[".png"]}}]});
          const writer = await file.createWritable();
          try { await writer.write(blob); await writer.close(); }
          catch (err) { await writer.abort().catch(()=>{}); throw err; }
        } else {
          const link = document.createElement("a");
          link.href = URL.createObjectURL(blob); link.download = name; link.click();
          setTimeout(()=>URL.revokeObjectURL(link.href),60000);
        }
        dialog.close();
      } catch (err) {
        if (err.name === "AbortError") dialog.close();
        else text.textContent = "保存失败：" + err.message;
      } finally { save.disabled = false; }
    };
    dialog.append(save);
  }
  dialog.append(cancel);
  parent.append(dialog);
  return new Promise(resolve => {
    dialog.onclose = () => { dialog.remove(); resolve(); };
    dialog.showModal();
  });
}

// A displacement map samples the actual slide pixels, including ink and live media.
// For 2× zoom, each output pixel samples halfway between itself and the lens centre.
let presenterLensMap;
function lensMapURL() {
  if (presenterLensMap) return presenterLensMap;
  const map = document.createElement("canvas");
  map.width = map.height = 256;
  const context = map.getContext("2d"), pixels = context.createImageData(256, 256);
  for (let y = 0; y < 256; y++) {
    for (let x = 0; x < 256; x++) {
      const offset = (y * 256 + x) * 4;
      pixels.data[offset] = 255 - x;
      pixels.data[offset + 1] = 255 - y;
      pixels.data[offset + 3] = 255;
    }
  }
  context.putImageData(pixels, 0, 0);
  presenterLensMap = map.toDataURL();
  return presenterLensMap;
}

function presenterLens(stage, controls, button, onChange) {
  const tools = document.createElement("div"), lens = document.createElement("div");
  tools.className = "lens-tools";
  lens.className = "slide-lens";
  lens.hidden = true;
  lens.tabIndex = 0;
  lens.setAttribute("aria-label", "放大区域，可拖动或用方向键移动");
  const defs = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  defs.setAttribute("width", "0");
  defs.setAttribute("height", "0");
  defs.setAttribute("aria-hidden", "true");
  defs.style.position = "absolute";
  defs.innerHTML = '<defs><filter filterUnits="userSpaceOnUse" x="0" y="0" color-interpolation-filters="sRGB"><feImage x="0" y="0" preserveAspectRatio="none" result="map"/><feDisplacementMap in="SourceGraphic" in2="map" xChannelSelector="R" yChannelSelector="G"/></filter></defs>';
  const filter = defs.querySelector("filter"), image = defs.querySelector("feImage");
  filter.id = "slide-zoom-" + crypto.getRandomValues(new Uint32Array(1))[0];
  lens.style.backdropFilter = 'url("#' + filter.id + '")';
  stage.append(defs, lens);
  let large = false, side = 0, x, y, drag = null;
  let availableWidth=0, availableHeight=0;
  function position(left, top) {
    x = Math.max(0, Math.min(left, availableWidth - side));
    y = Math.max(0, Math.min(top, availableHeight - side));
    lens.style.left = x + "px";
    lens.style.top = y + "px";
  }
  function resize() {
    if (lens.hidden) return;
    // Reserve the space for the size buttons even when the toolbar is collapsed.
    const edge = controls.getBoundingClientRect(), area = stage.getBoundingClientRect();
    availableWidth = area.width - sizes.offsetWidth - 16;
    availableHeight = edge.top - area.top - 8;
    const previous = side;
    const capacity=Math.max(1,Math.floor(Math.min(availableWidth,availableHeight)));
    side = large ? Math.min(320,capacity) : Math.min(200,Math.max(1,Math.floor(capacity*.7)));
    lens.style.width = lens.style.height = side + "px";
    for (const element of [image, filter]) {
      element.setAttribute("width", side);
      element.setAttribute("height", side);
    }
    filter.querySelector("feDisplacementMap").setAttribute("scale", side / 2);
    position(x == null ? (stage.clientWidth-side)/2 : x+(previous-side)/2,
             y == null ? (stage.clientHeight-side)/2 : y+(previous-side)/2);
  }
  const sizes = document.createElement("div");
  sizes.className = "lens-sizes";
  sizes.setAttribute("role","group");
  sizes.setAttribute("aria-label","放大框大小");
  const toggle = button("放大镜", () => setOpen(lens.hidden));
  toggle.className = "lens-toggle";
  presenterIcon(toggle, "lens", "放大镜");
  toggle.setAttribute("aria-pressed", "false");
  const closeButton = button("×", () => {
    setOpen(false);
    const focusTarget = toggle.getClientRects().length ? toggle : tools.parentElement.querySelector(".controls-toggle");
    focusTarget?.focus({preventScroll:true});
  });
  closeButton.className = "lens-close";
  closeButton.type = "button";
  presenterIcon(closeButton,"close","关闭放大镜");
  closeButton.onkeydown = event => {
    if (event.key === " " || event.key === "Enter") event.stopPropagation();
  };
  lens.append(closeButton);
  function setOpen(open) {
    if (open === !lens.hidden) return;
    if (open && !image.hasAttribute("href")) image.setAttribute("href", lensMapURL());
    lens.hidden = !open;
    onChange(open);
    drag = null;
    toggle.setAttribute("aria-pressed", String(open));
    resize();
  }
  for (const [label, big] of [["大",true],["小",false]]) {
    const choice = button("", () => {
      large = big;
      for (const other of sizes.children) other.setAttribute("aria-pressed", String(other === choice));
      resize();
    });
    presenterIcon(choice, big?"larger":"smaller", "放大镜：" + label);
    choice.setAttribute("aria-pressed", String(large === big));
    sizes.append(choice);
  }
  lens.append(sizes);
  tools.append(toggle);
  lens.onpointerdown = event => {
    if (event.target.closest("button,.lens-sizes") || !event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    lens.focus({preventScroll:true});
    drag = {id:event.pointerId, dx:event.clientX-x, dy:event.clientY-y};
    lens.setPointerCapture(event.pointerId);
  };
  lens.onpointermove = event => {
    if (event.pointerId === drag?.id) position(event.clientX-drag.dx, event.clientY-drag.dy);
  };
  lens.onlostpointercapture = () => { drag = null; };
  lens.onclick = event => event.stopPropagation();
  lens.onkeydown = event => {
    const delta = {ArrowLeft:[-12,0], ArrowRight:[12,0], ArrowUp:[0,-12], ArrowDown:[0,12]}[event.key];
    if (delta) {
      event.preventDefault(); event.stopPropagation();
      position(x+delta[0], y+delta[1]);
    }
  };
  return {tools, resize, close() { setOpen(false); }};
}

function presenterMenu(stage, deck, pageIndex, go, exit, button) {
  const backdrop = document.createElement("div"), menu = document.createElement("div");
  backdrop.className = "show-menu-backdrop";
  menu.className = "show-page-menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", "放映导航");
  backdrop.hidden = true;
  backdrop.append(menu);
  stage.append(backdrop);
  let previousFocus, left, top;
  function close() {
    if (backdrop.hidden) return;
    backdrop.hidden = true;
    if (previousFocus?.isConnected) previousFocus.focus({preventScroll:true});
  }
  function item(label, action, disabled = false) {
    const b = button(label, action);
    b.setAttribute("role", "menuitem");
    b.disabled = disabled;
    return b;
  }
  function pick(index) { close(); go(index); }
  function place() {
    menu.style.left = Math.max(0, Math.min(left, stage.clientWidth-menu.offsetWidth)) + "px";
    menu.style.top = Math.max(0, Math.min(top, stage.clientHeight-menu.offsetHeight)) + "px";
  }
  function listPages() {
    const index = pageIndex();
    menu.replaceChildren(...deck.order.map((key, i) => {
      const b = item("第 " + (i+1) + " 页　" + deck.slides[key].title, () => pick(i));
      if (i === index) b.setAttribute("aria-current", "page");
      return b;
    }));
    place();
    menu.children[index].focus({preventScroll:true});
    menu.children[index].scrollIntoView({block:"nearest"});
  }
  function open(clientX, clientY) {
    if (backdrop.hidden) previousFocus = document.activeElement;
    const rect = stage.getBoundingClientRect(), index = pageIndex();
    left = clientX-rect.left; top = clientY-rect.top;
    menu.replaceChildren(item("上一页", () => pick(index-1), index === 0),
      item("下一页", () => pick(index+1), index === deck.order.length-1),
      item("定位到…", listPages), item("结束放映", () => { close(); exit(); }));
    backdrop.hidden = false;
    place();
    menu.querySelector(":enabled").focus({preventScroll:true});
  }
  backdrop.onclick = event => { event.stopPropagation(); if (event.target === backdrop) close(); };
  backdrop.onkeydown = event => {
    if (event.key === "Escape" || event.key === "Tab") { event.preventDefault(); close(); }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const choices = [...menu.querySelectorAll("button:enabled")];
      choices[(choices.indexOf(document.activeElement)+(event.key==="ArrowDown"?1:-1)+choices.length)%choices.length].focus();
    }
    event.stopPropagation();
  };
  return {open, close, get visible() {return !backdrop.hidden;}};
}
