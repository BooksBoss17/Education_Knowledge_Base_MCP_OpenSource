/* Shared by the editor, presenter and exported offline document. */
window.Classpage = (() => {
  const el = (tag, cls) =>
    Object.assign(document.createElement(tag), { className: cls || "" });
  const initialStyles = new WeakMap();
  const fittedTextSizes = new WeakMap();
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
  // Draw typed numeric geometry. Do not parse markup supplied by a presentation.
  let geometryId=0;
  const inkColor=(v,fallback="none")=>/^#[a-f0-9]{6}$/i.test(v)?v:fallback;
  const finite=(v,def,min=-1e6,max=1e6)=>Number.isFinite(v)?Math.min(max,Math.max(min,v)):def;
  function svgNode(parent,name,attributes) {
    const node=document.createElementNS("http://www.w3.org/2000/svg",name);
    for(const [key,value] of Object.entries(attributes))node.setAttribute(key,String(value));
    if(parent)parent.append(node);
    return node;
  }
  function paintStops(brush) {
    return Array.isArray(brush?.stops)?brush.stops.filter(x=>Array.isArray(x)&&x.length>=2).slice(0,128).sort((a,b)=>a[0]-b[0]):[];
  }
  function brushCSS(brush) {
    const colors=paintStops(brush).map(s=>inkColor(s[1],"#ffffff")+Math.round(finite(s[2],1,0,1)*255).toString(16).padStart(2,"0")+" "+finite(s[0],0,0,1)*100+"%");
    if(colors.length<2)return "none";
    const lead=brush.radial?"radial-gradient(ellipse,":"linear-gradient("+(finite(brush.angle,0)+90)+"deg,";
    return lead+colors.join(",")+")";
  }
  function paintSVG(defs,brush) {
    const stops=paintStops(brush);
    if(!stops.length)return inkColor(brush?.color);
    const id="keye-paint-"+(++geometryId),angle=finite(brush.angle,0)*Math.PI/180;
    const dx=Math.cos(angle)/2,dy=Math.sin(angle)/2;
    const shape=brush.radial?svgNode(defs,"radialGradient",{id}):
      svgNode(defs,"linearGradient",{id,x1:.5-dx,y1:.5-dy,x2:.5+dx,y2:.5+dy});
    for(const s of stops)svgNode(shape,"stop",{offset:finite(s[0],0,0,1),
      "stop-color":inkColor(s[1],"#000000"),"stop-opacity":finite(s[2],1,0,1)});
    return "url(#"+id+")";
  }
  function tipSVG(defs,kind,color) {
    const d={arrow:"M0 0L5 2.5L0 5L1 2.5Z",triangle:"M0 0L5 2.5L0 5Z",
      stealth:"M0 0L5 2.5L0 5L1.5 2.5Z",oval:"M0 2.5A2.5 2.5 0 1 0 5 2.5A2.5 2.5 0 1 0 0 2.5Z",
      diamond:"M0 2.5L2.5 0L5 2.5L2.5 5Z"}[kind];
    if(typeof d!=="string")return "none";
    const id="keye-tip-"+(++geometryId);
    const m=svgNode(defs,"marker",{id,refX:4.65,refY:2.5,viewBox:"0 0 5 5",markerWidth:4,markerHeight:4,orient:"auto-start-reverse"});
    svgNode(m,"path",{d,fill:color});
    return "url(#"+id+")";
  }
  function showDrawing(face,obj) {
    const draw=obj.pptDrawing;
    if(!Array.isArray(draw?.paths))return;
    const w=finite(draw.width,obj.w,.001),h=finite(draw.height,obj.h,.001);
    // A perfectly horizontal or vertical edge can have a zero-area Office
    // anchor. Layout engines round its very thin Keye box to zero and skip
    // painting the entire SVG, including markers. Pad the drawing viewport
    // symmetrically without scaling the ink or changing the anchor.
    const padX=obj.w<1&&w<1?(2-w)/2:0,padY=obj.h<1&&h<1?(2-h)/2:0;
    const viewBox=[-padX,-padY,w+2*padX,h+2*padY].join(" ");
    const root=svgNode(null,"svg",{class:"ppt-drawing",viewBox,
      preserveAspectRatio:"none","aria-hidden":"true"});
    if(padX)Object.assign(root.style,{left:(obj.w/2-1)+"px",width:"2px"});
    if(padY)Object.assign(root.style,{top:(obj.h/2-1)+"px",height:"2px"});
    const defs=svgNode(root,"defs",{});
    const line=draw.stroke||{},brush=draw.paint||{};
    const stroke=paintSVG(defs,line),color=obj.fill!==draw.base?inkColor(obj.fill):paintSVG(defs,brush);
    const strength=finite(line.width,1,.01,5000);
    const dash=({dash:[4,3],dot:[1,2],dashDot:[4,2,1,2],lgDash:[8,3],lgDashDot:[8,3,1,3],
      lgDashDotDot:[8,3,1,3,1,3],sysDot:[1,1],sysDash:[3,1],sysDashDot:[3,1,1,1],sysDashDotDot:[3,1,1,1,1,1]})[line.dash];
    const tip=tipSVG(defs,line.headEnd,stroke),end=tipSVG(defs,line.tailEnd,stroke);
    for(const part of draw.paths.slice(0,5000)) {
      if(!part || typeof part.d!=="string" || part.d.length>2000000 || !/^[MLHVCQATZ0-9eE., +\-]+$/.test(part.d))continue;
      const attrs={d:part.d,fill:part.open?"none":color,"fill-opacity":finite(brush.alpha,1,0,1),
        stroke:part.noStroke?"none":stroke,"stroke-width":strength,"stroke-opacity":finite(line.alpha,1,0,1),
        "stroke-linejoin":"round","stroke-linecap":"round","marker-start":tip,"marker-end":end};
      if(Array.isArray(dash))attrs["stroke-dasharray"]=dash.map(v=>strength*v).join(" ");
      svgNode(root,"path",attrs);
    }
    face.style.background="transparent";
    face.style.overflow="visible";
    face.prepend(root);
  }
  function renderChart(face,obj) {
    // The editable TSV stays authoritative. The cache describes presentation
    // only. Chart strings always enter text nodes, never executable markup.
    const meta=obj.pptChart;
    const data=obj.text.split(/\r?\n/).filter(t=>t.trim()).map(t=>t.split("\t"));
    const n=data.length,cols=Math.max(0,...data.slice(0,4096).map(r=>r.length-1));
    if(!n||!cols||cols>32||n>4096||n*cols>16000)return false;
    const labels=data.map(row=>row[0]);
    const values=data.map(r=>Array.from({length:cols},(_,j)=>{
      const s=r[j+1]?.trim(),v=Number(s);
      return s&&Number.isFinite(v)&&Math.abs(v)<=1e100?v:null;
    }));
    if(!values.some(row=>row.some(Number.isFinite)))return false;
    const w=Math.max(160,obj.w),h=Math.max(110,obj.h);
    const font=finite(obj.size,12,6,Math.min(w*.09,h*.085));
    const ink=inkColor(obj.color,"#24395A"),title=typeof meta.title==="string"?meta.title:"";
    const root=svgNode(face,"svg",{viewBox:"0 0 "+w+" "+h,role:"img","aria-label":title||obj.name,
      width:"100%",height:"100%",class:"ppt-chart",preserveAspectRatio:"none"});
    const number=v=>Math.abs(v)<1e-12?"0":String(Number(v.toPrecision(5)));
    const label=(x,y,text,space,anchor="middle",strong=false)=>{
      const size=strong?font*1.18:font;
      const s=String(text??"").slice(0,500);
      let used=0,shown="";
      for(const ch of s){
        used+=(ch.codePointAt(0)<128 ? .59 : 1)*size;
        if(used>space)break;
        shown+=ch;
      }
      const node=svgNode(root,"text",{x,y,fill:ink,"font-size":size,"font-weight":strong?700:400,
        "text-anchor":anchor,"dominant-baseline":"central"});
      node.textContent=s===shown?shown:Array.from(shown).slice(0,-1).join("")+"…";
      if(s!==shown)svgNode(node,"title",{}).textContent=s;
    };
    const palette=i=>inkColor(meta.palette?.[i%6],"#286bd8");
    const hue=i=>inkColor(meta.colors?.[i],palette(i));
    const pie=meta.kind==="pie"||meta.kind==="doughnut",horizontal=meta.kind==="bar";
    const names=Array.from({length:cols},(_,j)=>String(meta.series?.[j]||"系列 "+(j+1)));
    const cap=title?font*2.4:font;
    if(title)label(w/2,font*1.1,title,w-8,"middle",true);
    const keyColor=i=>pie?inkColor(meta.pointColors?.[i],palette(i)):hue(i);
    const count=pie?n:cols,keys=pie?labels:names;
    const legend=meta.legend?Math.min(count,Math.max(1,Math.floor(w/(font*5)))):0;
    if(legend){
      const space=w/legend;
      for(let i=0;i<legend;i++){
        const left=i*space+font*.6;
        svgNode(root,"rect",{x:left,y:h-font*1.25,width:font*.8,height:font*.8,fill:keyColor(i)});
        label(left+font*1.2,h-font*.88,keys[i],space-font*2.25,"start");
      }
    }
    const bottom=h-(legend?font*2:font*.4);
    if(pie){
      const total=values.reduce((a,v)=>a+Math.abs(v[0]||0),0);
      const radius=Math.min(w,bottom-cap)*.46,cx=w/2,cy=(cap+bottom)/2;
      const inner=meta.kind==="doughnut"?radius*.55:0;
      const point=(r,a)=>[cx+Math.cos(a)*r,cy+Math.sin(a)*r].join(" ");
      let angle=-Math.PI/2;
      for(let i=0;i<n;i++){
        const v=Math.abs(values[i][0]||0);
        if(!v)continue;
        const span=Math.min(Math.PI*2-1e-7,Math.PI*2*v/total);
        const end=angle+span,big=span>Math.PI?1:0;
        const outer="M"+point(radius,angle)+"A"+radius+" "+radius+" 0 "+big+" 1 "+point(radius,end);
        const tail=inner?"L"+point(inner,end)+"A"+inner+" "+inner+" 0 "+big+" 0 "+point(inner,angle):"L"+cx+" "+cy;
        const sector=svgNode(root,"path",{d:outer+tail+"Z",fill:keyColor(i),stroke:"#fff","stroke-width":.75});
        svgNode(sector,"title",{}).textContent=labels[i]+" "+values[i][0];
        if(meta.values && span>.42){
          const mid=angle+span/2;
          const node=svgNode(root,"text",{x:cx+Math.cos(mid)*radius*.77,y:cy+Math.sin(mid)*radius*.77,
            "font-size":font,"text-anchor":"middle","dominant-baseline":"central",fill:"#fff"});
          node.textContent=number(values[i][0]);
        }
        angle=end;
      }
      return true;
    }
    const stacked=!!meta.stacked;
    let lo=0,hi=0;
    for(const row of values) {
      const pos=row.map(v=>Math.max(0,v||0)),neg=row.map(v=>Math.min(0,v||0));
      hi=Math.max(hi,stacked?pos.reduce((a,b)=>a+b):Math.max(...pos));
      lo=Math.min(lo,stacked?neg.reduce((a,b)=>a+b):Math.min(...neg));
    }
    if(lo===hi)hi=1;
    const pad=meta.values&&!stacked;
    const left=Math.min(w*.29,font*(horizontal?7.1:4.9)),right=w-font*(horizontal&&pad?4:1.4);
    const labelsY=bottom-font*.7;
    const base=labelsY-font*(pad && !horizontal && lo<0?2.1:1.1),top=cap+font*(pad?1.2:.2);
    const interval=(horizontal?base-top:right-left)/n;
    const offset=v=>(v-lo)/(hi-lo);
    const position=v=>horizontal?left+offset(v)*(right-left):base-offset(v)*(base-top);
    const grid=(a,b,c,d,v)=>svgNode(root,"line",{x1:a,y1:b,x2:c,y2:d,
      stroke:v===0?"#758498":"#dce3ed","stroke-width":v===0?1.25:.7});
    for(let j=0;j<5;j++){
      const v=lo+(hi-lo)*j/4,p=position(v);
      if(horizontal){grid(p,top,p,base,v);label(p,labelsY,number(v),(right-left)/4);}
      else {grid(left,p,right,p,v);label(left-font*.55,p,number(v),left-font*.7,"end");}
    }
    if(lo<0&&hi>0&&!Number.isInteger(offset(0)*4)){
      const p=position(0);
      if(horizontal)grid(p,top,p,base,0);else grid(left,p,right,p,0);
    }
    const step=Math.max(1,Math.ceil(font*(horizontal?1.5:4.2)/interval));
    let x=Array.from({length:n},(_,i)=>(horizontal?top:left)+(i+.5)*interval);
    if(meta.kind==="scatter"){
      const xs=labels.map(Number);
      if(xs.every(Number.isFinite) && Math.max(...xs)>Math.min(...xs)){
        const min=Math.min(...xs),max=Math.max(...xs);
        x=xs.map(v=>left+(right-left)*(v-min)/(max-min));
      }
    }
    for(let i=0;i<n;i+=step) {
      if(horizontal)label(left-font*.4,x[i],labels[i],left-font,"end");
      else label(x[i],labelsY,labels[i],interval*step*.96);
    }
    const hint=(node,i,j)=>{svgNode(node,"title",{}).textContent=names[j]+" · "+labels[i]+" "+values[i][j];};
    const up=Array(n).fill(0),down=Array(n).fill(0),placed=[];
    function pointLabel(x,y,s,width){
      const dx=Math.min(width,font*(.65*s.length+.3));
      const fits=v=>v>cap-font*.8&&v<labelsY-font*1.4&&placed.every(box=>
        Math.abs(x-box.x)>(dx+box.dx)/2 || Math.abs(v-box.y)>font*1.65);
      for(const sign of [1,-1]){
        const v=y-sign*font*.9;
        if(fits(v)){
          label(x,v,s,width);
          placed.push({x,y:v,dx});return;
        }
      }
    }
    for(let j=0;j<cols;j++){
      const color=hue(j),line=["line","area","scatter"].includes(meta.kind);
      const bar=interval*.72/(stacked?1:cols);
      let path="";
      for(let i=0;i<n;i++){
        const v=values[i][j];
        if(v===null)continue;
        const previous=v<0?down:up,start=stacked?previous[i]:0;
        const a=position(start),b=position(start+v);
        if(stacked)previous[i]+=v;
        if(line){
          const next=meta.kind!=="scatter" && i && values[i-1][j]!==null;
          if(meta.kind==="area" && next){
            const d="M"+x[i-1]+" "+a+"L"+x[i-1]+" "+position(values[i-1][j])+"L"+x[i]+" "+b+"L"+x[i]+" "+a+"Z";
            svgNode(root,"path",{d,fill:color,"fill-opacity":.38});
          }
          path+=(next?"L":"M")+x[i]+" "+b;
          if(n<160||meta.kind==="scatter")
            hint(svgNode(root,"circle",{cx:x[i],cy:b,r:Math.max(1,font*.23),fill:color}),i,j);
        }else{
          const u=x[i]-.36*interval+(stacked?0:j*bar);
          const coords=horizontal?{x:Math.min(a,b),y:u,width:Math.abs(b-a),height:bar}
            :{x:u,y:Math.min(a,b),width:bar,height:Math.abs(b-a)};
          hint(svgNode(root,"rect",{...coords,fill:color}),i,j);
        }
        if(meta.values && n*cols<42 && (!stacked||Math.abs(b-a)>font*1.4)){
          const u=line||stacked?x[i]:x[i]-.36*interval+(j+.5)*bar;
          const p=stacked?(a+b)/2:b+(horizontal?1:-1)*font*.64*(v<0?-1:1);
          if(line)pointLabel(u,b,number(v),interval);
          else if(horizontal)label(p,u,number(v),font*5,stacked?"middle":v<0?"end":"start");
          else label(u,p,number(v),line?interval:bar);
        }
      }
      if(path && meta.kind!=="scatter")svgNode(root,"path",{d:path,fill:"none",stroke:color,"stroke-width":font*.16});
    }
    return true;
  }
  function imageKey(img,hex) {
    const key=inkColor(hex,"");
    if(!key)return;
    // Preserve the source bytes. Apply the colour key to a local, bounded drawing
    // surface at display time. Animated GIFs retain their original sequence.
    if(/^data:image\/gif/i.test(img.src))return;
    const apply=()=>{
      const w=img.naturalWidth,h=img.naturalHeight;
      if(!w||!h||w*h>12000000||!img.isConnected)return;
      const canvas=el("canvas","keyed-image");
      canvas.width=w;canvas.height=h;
      try {
        const ctx=canvas.getContext("2d",{willReadFrequently:true});
        ctx.drawImage(img,0,0);
        const pixels=ctx.getImageData(0,0,w,h), bytes=pixels.data;
        const match=parseInt(key.slice(1),16), r=match>>16,g=(match>>8)&255,b=match&255;
        for(let i=0;i<bytes.length;i+=4)
          if(bytes[i]===r&&bytes[i+1]===g&&bytes[i+2]===b)bytes[i+3]=0;
        ctx.putImageData(pixels,0,0);
        canvas.style.cssText=img.style.cssText;
        canvas.setAttribute("aria-label",img.alt);
        img.style.display="none";
        img.after(canvas);
      } catch {
        // If the browser cannot decode on a readable canvas, keep the original image.
      }
    };
    if(img.complete)queueMicrotask(apply);
    else img.addEventListener("load",apply,{once:true});
  }
  function finishPpt(box,face,obj) {
    if(obj.pptDrawing)showDrawing(face,obj);
    if(Array.isArray(obj.pptShadow) && obj.pptShadow.length===5){
      const [x,y,blur,hex,alpha]=obj.pptShadow,color=inkColor(hex,"#000000")+
        Math.round(255*finite(alpha,1,0,1)).toString(16).padStart(2,"0");
      const limit=v=>finite(v,0,-200,200);
      box.style.filter="drop-shadow("+limit(x)+"px "+limit(y)+"px "+Math.abs(limit(blur))/2+"px "+color+")";
    }
    const img=face.querySelector(":scope > img");
    if(img && Array.isArray(obj.pptCrop) && obj.pptCrop.length===4) {
      const [l,t,r,b]=obj.pptCrop.map(x=>finite(x,0,-50,50));
      const w=1-l-r,h=1-t-b;
      if(w>.001&&h>.001) {
        face.style.overflow="hidden";
        face.style.position="relative";
        Object.assign(img.style,{position:"absolute",left:-100*l/w+"%",top:-100*t/h+"%",
          width:100/w+"%",height:100/h+"%",transform:"none"});
      }
    }
    if(img && Number.isFinite(obj.pptOpacity))img.style.opacity=finite(obj.pptOpacity,1,0,1);
    if(obj.pptRound)face.style.borderRadius="50%";
    if(img && Array.isArray(obj.pptLuminance)) {
      const [a,b]=obj.pptLuminance,contrast=finite(b,0,-1,1);
      img.style.filter="brightness("+(1+finite(a,0,-1,1))+") contrast("+(1+contrast)+")";
    }
    if(Array.isArray(obj.pptFlip)) {
      const [x,y]=obj.pptFlip;
      for(const node of face.querySelectorAll(":scope > img,:scope > .ppt-drawing,:scope > video"))
        node.style.scale=(x?-1:1)+" "+(y?-1:1);
    }
    if(img && obj.pptChroma)imageKey(img,obj.pptChroma);
    return box;
  }
  function fitPlainText(face, size) {
    // A plain label has no rich-text frame to fit it. Measure the actual
    // clipping element, including soft line breaks, after it joins the canvas.
    // Keep both the authored size and the object's geometry intact.
    const text = face.firstChild;
    const fit = () => {
      if (!face.isConnected || face.firstChild !== text || !face.clientHeight || !face.clientWidth) return;
      const fits = px => {
        face.style.fontSize = px + "px";
        return face.scrollHeight <= face.clientHeight && face.scrollWidth <= face.clientWidth;
      };
      if (fits(size)) {
        fittedTextSizes.delete(face);
        return;
      }
      let low = 1, high = size;
      for (let i = 0; i < 12 && high - low > .05; i++) {
        const mid = (low + high) / 2;
        if (fits(mid)) low = mid;
        else high = mid;
      }
      face.style.fontSize = low + "px";
      fittedTextSizes.set(face, face.style.fontSize);
    };
    queueMicrotask(() => {
      fit();
      if (document.fonts?.status === "loading") document.fonts.ready.then(fit);
    });
  }
  function renderObject(obj, assetURL, live = false, wheelNavigation = false, resume = null) {
    const box = el("div", "layer"),
      face = el("div", "visual");
    if (obj.shape) face.dataset.geometry = obj.shape;
    if (live && obj.pptJump!=null) box.style.cursor="pointer";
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
      } else face.append(StudioComponent.create(obj, live, wheelNavigation, false, resume, assetURL));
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
        if(obj.pptChart && renderChart(face,obj))return finishPpt(box,face,obj);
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
          return finishPpt(box,face,obj);
        }
        face.textContent = obj.text;
        if (obj.type === "text" && obj.text && !obj.original && !obj.pptText &&
            !obj.pptLines && !obj.pptDrawing && !obj.shape) {
          fitPlainText(face, obj.size);
        }
        if (obj.type === "text" && obj.original?.text === obj.text && Array.isArray(obj.pptLines)) {
          face.textContent = obj.pptLines.join("\n");
          face.style.whiteSpace = "pre";
        }
        if (obj.type === "formula") {
          face.style.fontFamily = '"STIX Two Math","Cambria Math",serif';
          const math = obj.omml ? StudioComponent.officeFormula(obj.omml) : formula(obj.text);
          StudioRichText.styleFormula(math, obj.font);
          if (math) face.replaceChildren(math);
          if (!obj.text.trim() && !math?.textContent) face.classList.add("empty-equation");
        }
      }
    }
    return finishPpt(box,face,obj);
  }
  function styleCanvas(canvas, deck, slide, assetURL) {
    canvas.className = "slide-canvas";
    Object.assign(canvas.style, {
      width: deck.width + "px",
      height: deck.height + "px",
      backgroundColor: slide.background,
      backgroundRepeat: slide.backdrop && slide.pptTile ? "repeat" : "no-repeat",
      backgroundSize: slide.backdrop && Array.isArray(slide.pptTile) && slide.pptTile.length===2
        ? slide.pptTile.map(v=>finite(v,96,1,1e5)+"px").join(" ") : "100% 100%",
      backgroundImage: slide.backdrop
        ? 'url("' + assetURL(slide.backdrop) + '")'
        : brushCSS(slide.pptBackground),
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
  // Decorative image entrances never consume a click or change layer geometry.
  function enterStack(canvas, slide) {
    if (!slide.order.some(id => slide.elements[id].entryMotion) ||
        matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const animations = [];
    for (const layer of canvas.children) {
      const id = layer.dataset.object, obj = slide.elements[id];
      if (obj?.type !== "image" || !layer.firstElementChild) continue;
      const front = obj.entryMotion === "stackFront";
      if (!front && obj.entryMotion !== "stackBack") continue;
      // A user-authored animation takes precedence over the decorative entrance.
      if (slide.steps.some(step => step.target === id)) continue;
      const [x, y, turn] = front ? [-26, -14, -1.35] : [22, 6, 0.8];
      const pose = k => `translate(${x*k}px,${y*k}px) rotate(${turn*k}deg) scale(${1-0.014*k})`;
      animations.push(layer.firstElementChild.animate([
        {transform:pose(1), easing:"cubic-bezier(.22,.64,.34,1)"},
        {transform:pose(-0.11), offset:0.59, easing:"cubic-bezier(.32,0,.23,1)"},
        {transform:pose(0)}
      ], {id:"stack-entry", duration:680, delay:front ? 145 : 45, fill:"backwards"}));
    }
    if (!animations.length) return;
    function settle() {
      canvas.removeEventListener("pointerdown", settle, true);
      for (const animation of animations) animation.cancel();
      animations.length = 0;
    }
    // Start editing at the authored position even during the first fraction of a second.
    canvas.addEventListener("pointerdown", settle, true);
    Promise.allSettled(animations.map(animation => animation.finished)).then(settle);
    return settle;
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
      const media=step.duration===20 && step.effect?.startsWith("media-");
      const length=media?finite(step.pptMediaDuration,20,20,86400):step.duration;
      const offset=["in-Appear","out-Appear","out-Disappear"].includes(step.effect)
        ? finite(step.pptShowAt,0,0,length) : 0;
      group.push({ ...step, time:t+offset, duration:length-offset });
      last = t;
      end = t + length;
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
    // The animated visual sits inside the hit target. Hiding only the child
    // leaves a transparent box above media. Paragraphs share one layer.
    function visibility(node, value) {
      node.style.visibility = value;
      const layer = node.parentElement;
      if (layer?.hasAttribute("data-object")) layer.inert = value === "hidden";
    }
    const animatedNodes=new Set(nodes.values());
    for(const s of slide.steps)for(const node of targets(s))animatedNodes.add(node);
    for (const node of animatedNodes) {
      if (!initialStyles.has(node)) initialStyles.set(node, node.style.cssText);
      node.style.cssText = initialStyles.get(node);
      if (node.parentElement?.inert) visibility(node, node.style.visibility);
      // Animation snapshots can precede the first layout or a webfont load.
      // Restore the measured size as well when seeking or stepping backwards.
      if (fittedTextSizes.has(node)) node.style.fontSize = fittedTextSizes.get(node);
      const counter = node.querySelector(".number-reveal");
      if (counter) counter.remove();
    }
    const seen = new Set();
    for (const s of slide.steps) {
      for(const node of targets(s)){
        if (!seen.has(node) && StudioMotion.describe(s.effect).group === "in") visibility(node, "hidden");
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
        if (spec.group === "out") visibility(node, "hidden");
        else if (spec.group === "in") visibility(node, "visible");
        else {
          for (const [key, value] of Object.entries(frames.at(-1)))
            if (key !== "offset") node.style[key] = value;
        }
      };
      if (spec.group === "in" || spec.group === "out")
        visibility(node, "visible");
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
  // Keep notes and popovers clear of the bottom bar, including when it wraps.
  function presenterLayout(stage, controls, notes, resizeLens) {
    function measure() {
      const bottom = controls.offsetHeight + 18;
      notes.style.bottom = bottom + "px";
      controls.style.setProperty("--bar-space", bottom + "px");
      stage.style.setProperty("--bar-space", bottom + "px");
      const bar=controls.getBoundingClientRect();
      for (const panel of controls.querySelectorAll(".ink-settings:not([hidden])")) {
        const anchor=panel.parentElement.querySelector('[aria-expanded="true"]');
        if (!anchor || !panel.offsetWidth) continue;
        const box=anchor.getBoundingClientRect();
        const half = panel.offsetWidth / 2;
        const center = box.left + box.width / 2;
        const offset = Math.max(half + 8, Math.min(stage.clientWidth - half - 8, center)) - bar.left;
        panel.style.setProperty("--anchor", Math.round(offset)+"px");
      }
      resizeLens();
    }
    const observer = new ResizeObserver(measure);
    observer.observe(controls);
    observer.observe(stage);
    // The same toolbar hosts two independent ink palettes, one for each canvas.
    const observeFlyouts=()=>{
      for (const n of controls.querySelectorAll(".ink-settings")) observer.observe(n);
    };
    observeFlyouts();
    measure();
    return {observeFlyouts, dispose() {
      observer.disconnect();
      controls.style.removeProperty("--bar-space");
      stage.style.removeProperty("--bar-space");
    }};
  }
  function play(deck, assetURL, stage, controls, opts = {}) {
    let lastSlide = null;
    let page = Math.max(0, Math.min(deck.order.length - 1, opts.page || 0)),
      step = opts.step || 0,
      cancel = () => {};
    stage.classList.add("show-stage");
    controls.classList.add("show-controls");
    for (const host of [stage, controls]) host.classList.toggle("presenter-dark", opts.darkToolbar === true);
    // Center the canvas before attaching it. Otherwise the board's slide-out
    // transition also animates the first layout from translate(0, 0).
    let canvas = el("div", "slide-canvas"),
      underlay = null,
      transitionAnimation = null,
      settleEntry = null,
      finishMorph = null;
    const status = el("span","show-progress"),
      notes = el("aside", "speaker-notes");
    notes.hidden = true;
    const noteBody=el("div","notes-body");
    const noteHead=el("header","notes-head");
    noteHead.append("演讲备注",presenterIcon(button("",()=>toggleNotes(false)),"close","关闭备注"));
    notes.append(noteHead,noteBody);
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
    function adjacent(delta) {
      let index=page+delta;
      while(index>=0 && index<deck.order.length && deck.slides[deck.order[index]].pptSkip) index+=delta;
      return index;
    }
    function nextIndex() {
      return active().findIndex((g,i) => i > step && g.length);
    }
    function next() {
      const index = nextIndex();
      if (index >= 0) {
        step = index;
        draw(false);
      } else if (adjacent(1)<deck.order.length) {
        page=adjacent(1);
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
      } else if (adjacent(-1)>=0) {
        page=adjacent(-1);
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
        if(!deciding && !boards.active)goToPage(adjacent(1));
      },delay);
    }
    function draw(change, instant = false, rewind = null) {
      const retained = new Set();
      if (change || instant) ink.end();
      settleEntry?.();
      settleEntry = null;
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
          canvas = el("div", "slide-canvas");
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
      noteBody.textContent = current().notes || current().title;
      cancel = animate(canvas, current(), step, instant, instant, blocks, retained);
      if (change) settleEntry = enterStack(canvas, current());
      for(const group of triggered.values()) cancel.triggerGroup(group,true);
      const stepNumber=blocks.slice(1,step+1).filter(g=>g.length).length;
      const position=el("b"), divider=el("i","progress-divider"), progress=el("small");
      position.textContent=(page+1)+" / "+deck.order.length;
      divider.textContent="　·　步骤 ";
      presenterIcon(progress,"step").append(String(stepNumber));
      progress.hidden=!blocks.slice(1).some(g=>g.length);
      status.setAttribute("aria-label","第 "+(page+1)+" 页，共 "+deck.order.length+" 页，步骤 "+stepNumber);
      status.replaceChildren(position,divider,progress);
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
        case "ArrowUp": goToPage(adjacent(-1)); break;
        case "ArrowDown": goToPage(adjacent(1)); break;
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
    const lens = presenterLens(stage, controls, button, ink.setLensActive);
    ink.tools.addEventListener("click", lens.close);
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
    const exit=opts.close ? button("退出", () => requestExit()) : null;
    function toggleNotes(visible) {
      notes.hidden=!visible;
      notesButton.setAttribute("aria-pressed",String(visible));
    }
    const notesButton=presenterIcon(button("",()=>toggleNotes(notes.hidden)),"note","备注");
    toggleNotes(false);
    presenterIcon(screenshot,"camera","保存截图");
    if (exit) presenterIcon(exit,"leave","退出");
    controls.replaceChildren(status, ink.tools, lens.tools, screenshot, notesButton);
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
    }
    controls.append(toggle);
    const slideTools=[...controls.children];
    let slideCollapsed=true;
    // An already open pre-update desktop host can still serve its old list of scripts.
    const boards=typeof createPresentationBoards==="function"
      ? createPresentationBoards(deck,stage,changeBoardMode,()=>deciding)
      : {active:false,dirty:false,edits:()=>[],resize(){},dispose(){}};
    setControlsCollapsed(true);
    // Both sides drive the same timeline, even when the bottom tools are collapsed.
    for (const side of ["left", "right"]) {
      const group = el("nav", "show-side show-side-" + side);
      group.setAttribute("aria-label", side === "left" ? "左侧放映控制" : "右侧放映控制");
      const steps = el("div", "step-pair");
      for (const [kind, label, action] of [["prev", "上一步", previous], ["next", "下一步", next]]) {
        const stepButton = presenterIcon(button("", () => {
          if (!deciding && !menu.visible && !boards.active) action();
        }), kind, label);
        stepButton.type = "button";
        steps.append(stepButton);
      }
      group.append(steps);
      if (boards.entry) group.append(boards.entry(side));
      stage.append(group);
    }
    const layout = presenterLayout(stage, controls, notes, lens.resize);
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
        controls.replaceChildren(boards.status,boards.ink.tools,screenshot,...(exit?[exit]:[]),toggle);
      } else {
        controls.replaceChildren(...slideTools);
        if(remaining!==null){scheduleAdvance(remaining);remaining=null;}
      }
      canvas.inert=enter;
      boards.setActive(enter);
      layout.observeFlyouts();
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
      if (data.type === "studio-web-exit") {
        if (document.activeElement === frame && !frame.closest("[inert]")) {
          if (menu.visible) menu.close();
          else requestExit();
        }
        return;
      }
      if (data.type === "studio-contextmenu" && Number.isFinite(data.x) && Number.isFinite(data.y)) {
        const rect = frame.getBoundingClientRect();
        openMenu(rect.left + rect.width*Math.min(1,Math.max(0,data.x)), rect.top + rect.height*Math.min(1,Math.max(0,data.y)));
      } else if (data.type === "studio-wheel" && !ink.enabled && !menu.visible && Number.isFinite(data.delta))
        navigateByWheel(data.delta);
    }
    const click = (e) => {
      if (deciding || ink.enabled || boards.active || e.target.closest(".show-side,.board-pane,.board-tab,iframe.component-frame")) return;
      const source=e.target.closest("[data-object]")?.dataset.object;
      if (source && !e.target.closest("audio,video,button")) {
        const action=current().elements[source];
        const jump=action?.pptJumpId ? deck.order.indexOf(action.pptJumpId) : action?.pptJump;
        const destination=Number.isInteger(jump)?jump:({nextslide:adjacent(1),previousslide:adjacent(-1),
          firstslide:0,lastslide:deck.order.length-1})[jump];
        if(Number.isInteger(destination)){goToPage(destination);return;}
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
    const releaseHoldGuard = guardPresenterHold(stage, controls);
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
      menu.close();
    });
    ro.observe(stage);
    draw(true);
    const dispose = () => {
      manual.clear();
      saved.clear();
      clearTimeout(advanceTimer);
      ink.end();
      settleEntry?.();
      boards.dispose();
      stage.classList.remove("board-active");
      cancel();
      ro.disconnect();
      layout.dispose();
      transitionAnimation?.cancel();
      underlay?.remove();
      document.removeEventListener("keydown", key);
      releaseHoldGuard();
      stage.removeEventListener("click", click);
      stage.removeEventListener("studio-local-playback", localPlayback);
      stage.removeEventListener("wheel", wheel);
      controls.removeEventListener("wheel", wheel);
      stage.removeEventListener("contextmenu", contextMenu);
      controls.removeEventListener("contextmenu", contextMenu);
      controls.removeEventListener("pointerdown", menu.close);
      window.removeEventListener("message", componentMessage);
      window.removeEventListener("beforeunload",beforeUnload);
      controls.classList.remove("controls-collapsed", "presenter-dark");
      stage.classList.remove("presenter-dark");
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
    globalThis.KeyeDeckFonts?.activate(pack.deck,id=>pack.assets[id]);
    let dispose;
    function start() {
      dispose = play(pack.deck, id=>pack.assets[id],stage,controls,{
        inkQuestion:"保存笔迹并下载一份带批注的 HTML 幻灯片吗？",
        boardQuestion:"将幻灯片、黑板和笔迹合并下载为一份离线 HTML 文件吗？",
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
            node.replaceChildren(); node.removeAttribute("class"); node.removeAttribute("style");
          }
          doc.querySelectorAll("dialog.ink-exit").forEach(el=>el.remove());
          const payload = JSON.stringify(updated).replace(/</g,"\\u003c");
          doc.querySelector("#classpage-data").textContent = payload;
          const url = URL.createObjectURL(new Blob(["<!doctype html>",doc.outerHTML],{type:"text/html;charset=utf-8"}));
          const a = document.createElement("a");
          const boardsChanged=edits.some(e=>e.path[0]==="boards");
          a.href = url; a.download = (document.title || "幻灯片") + (boardsChanged?"-黑板.html":"-批注.html"); a.click();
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
  return { styleCanvas, mount, enterStack, renderObject, groups, timeline, enabled, animate, fit, play, playOffline };
})();
