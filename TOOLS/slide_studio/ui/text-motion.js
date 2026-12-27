// Split only the visual surface. The editable object and its source coordinates stay intact.
function studioParagraphLayers(face, object) {
  if (face._paragraphLayers) return face._paragraphLayers;
  const native=face.querySelectorAll(":scope > .ppt-text > .ppt-paragraph, :scope > .ppt-paragraph, :scope > .rt-body .rt-paragraph");
  if(native.length)return [...native];
  const image=face.firstElementChild, boxes=object.pptUnits?.paragraph;
  if(image?.tagName!=="IMG" || !Array.isArray(boxes) || boxes.length>500 ||
      !boxes.every(r=>Array.isArray(r)&&r.length===4&&r.every(Number.isFinite))) return null;
  const holes=[],layers=[];
  face.style.position="relative";
  for(const [x,y,w,h] of boxes){
    const layer=document.createElement("span"),glyph=image.cloneNode(false);
    Object.assign(layer.style,{position:"absolute",left:x*100+"%",top:y*100+"%",width:w*100+"%",height:h*100+"%",overflow:"hidden",pointerEvents:"none"});
    if(w>0&&h>0){
      Object.assign(glyph.style,{position:"absolute",left:-x/w*100+"%",top:-y/h*100+"%",width:100/w+"%",height:100/h+"%",maxWidth:"none"});
      layer.append(glyph);
      holes.push('<rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" fill="black"/>');
    }
    layers.push(layer);face.append(layer);
  }
  const mask='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1" preserveAspectRatio="none"><mask id="m"><rect width="1" height="1" fill="white"/>'+holes.join("")+'</mask><rect width="1" height="1" mask="url(#m)"/></svg>';
  image.style.maskImage='url("data:image/svg+xml,'+encodeURIComponent(mask)+'")';image.style.maskSize="100% 100%";
  face._paragraphLayers=layers;
  return layers;
}

/* Temporarily typeset individual text units; restore the original face at completion. */
function studioTextMotion(face, object, step, spec, frames, finished) {
  const text = object.text;
  if (
    !text ||
    step.unit === "object" ||
    !step.unit ||
    !["in", "out"].includes(spec.group)
  )
    return null;
  const pieces =
    step.unit === "paragraph"
      ? text.split(/(\n)/)
      : Array.from(
          new Intl.Segmenter("zh", {
            granularity: step.unit === "word" ? "word" : "grapheme",
          }).segment(text),
          (p) => p.segment,
        );
  const content = document.createElement("div"),
    original = [...face.childNodes];
  Object.assign(content.style, {
    height: "100%",
    fontFamily: getComputedStyle(face).fontFamily,
    fontSize: face.style.fontSize || object.size + "px",
    fontWeight: object.bold ? "bold" : "normal",
    color: object.color,
    textAlign: object.align,
  });
  const fragments = [];
  // Batch unusually long pieces of text to keep the number of animated DOM nodes bounded.
  const stride = Math.max(1, Math.ceil(pieces.length / 500));
  const image = face.firstElementChild;
  const locked = image?.tagName === "IMG" && object.original;
  const boxes = object.pptUnits?.[step.unit];
  if (image?.classList.contains("rt-body")) {
    const clone=image.cloneNode(true);
    content.append(clone);
    fragments.push(...StudioRichText.splitForMotion(clone,step.unit));
  } else if (locked) {
    // Animate crops of WPS's typeset glyphs. Browser font metrics cannot move them to a new line.
    if (!Array.isArray(boxes) || !boxes.length || boxes.length > 500) return null;
    const holes=[];
    content.style.position="relative";
    for (const rect of boxes) {
      if (!Array.isArray(rect) || rect.length!==4 || !rect.every(Number.isFinite)) return null;
      const [x,y,w,h]=rect;
      if(w<=0 || h<=0)continue;
      holes.push('<rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" fill="black"/>');
      const clip=document.createElement("span"), glyph=image.cloneNode(false);
      Object.assign(clip.style,{position:"absolute",left:x*100+"%",top:y*100+"%",width:w*100+"%",height:h*100+"%",overflow:"hidden"});
      Object.assign(glyph.style,{position:"absolute",left:-x/w*100+"%",top:-y/h*100+"%",width:100/w+"%",height:100/h+"%",maxWidth:"none"});
      clip.append(glyph);content.append(clip);fragments.push(clip);
    }
    const rest=image.cloneNode(false);
    const mask='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1" preserveAspectRatio="none"><mask id="m"><rect width="1" height="1" fill="white"/>'+holes.join("")+'</mask><rect width="1" height="1" mask="url(#m)"/></svg>';
    Object.assign(rest.style,{position:"absolute",inset:"0",width:"100%",height:"100%",maskImage:'url("data:image/svg+xml,'+encodeURIComponent(mask)+'")',maskSize:"100% 100%"});
    content.prepend(rest);
  } else for (let i = 0; i < pieces.length; i += stride) {
    const value = pieces.slice(i, i + stride).join("");
    if (!value.trim()) {
      content.append(document.createTextNode(value));
      continue;
    }
    const span = document.createElement("span");
    span.style.display = "inline-block";
    span.textContent = value;
    content.append(span);
    fragments.push(span);
  }
  if (!fragments.length) return null;
  face.replaceChildren(content);
  const total = step.duration * 1000,
    duration = fragments.length === 1 ? total : total * 0.45;
  const timeline = fragments.map((span, i) => {
    const delay = ((total - duration) * i) / Math.max(1, fragments.length - 1);
    const keys =
      spec.name === "Appear"
        ? spec.group === "in"
          ? [{ opacity: 0 }, { opacity: 1 }]
          : [{ opacity: 1 }, { opacity: 0 }]
        : frames;
    return span.animate(keys, {
      duration,
      delay,
      fill: "both",
      easing: "ease-out",
    });
  });
  const restore = () => {
    if (content.parentNode === face) face.replaceChildren(...original);
  };
  timeline.at(-1).onfinish = () => {
    restore();
    finished();
  };
  return () => {
    for (const a of timeline) {
      a.onfinish = null;
      a.cancel();
    }
    restore();
  };
}
