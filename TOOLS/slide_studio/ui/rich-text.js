// Paragraphs and Office Math are rendered by the same code on canvas, in previews and offline.
const StudioRichText = (() => {
  const ns = "http://schemas.openxmlformats.org/officeDocument/2006/math";
  const id = () => "r" + crypto.getRandomValues(new Uint32Array(3)).join("-");
  function create(obj) {
    if (obj.richText) return structuredClone(obj.richText);
    const paragraphs = obj.type === "formula" && obj.omml
      ? [{id:"p1",runs:[{id:"r1",kind:"math",omml:obj.omml}]}]
      : obj.text.replace(/\r\n?/g,"\n").split("\n").map((text,i) =>
          ({id:"p"+(i+1),runs:[{id:"r"+(i+1),kind:"text",text}]}));
    return {version:1,paragraphs};
  }
  const defaultFont = "Times New Roman, Microsoft YaHei";
  const family = (font) => {
    if (font === defaultFont) return '"Times New Roman","Microsoft YaHei","微软雅黑","Noto Sans SC",sans-serif';
    if (!font || ["system-ui","serif","sans-serif","monospace"].includes(font)) return font || "system-ui";
    const name = JSON.stringify(font);
    if (font === "Noto Sans SC" || font === "Noto Serif SC")
      return name + ',"STIX Two Math"' + (font === "Noto Sans SC" ? ",sans-serif" : ",serif");
    if (["LXGW WenKai","Ma Shan Zheng","Carlito","Comic Neue"].includes(font))
      return name + ',"Noto Sans SC","STIX Two Math",sans-serif';
    if (font === "STIX Two Math")
      return name + ',"Noto Sans SC",sans-serif';
    if (/^(宋体|simsun)$/i.test(font)) return '"宋体","SimSun","Songti SC","Noto Serif SC",serif';
    if (/^times new roman$/i.test(font)) return '"Times New Roman",Times,"宋体","SimSun","Noto Serif SC",serif';
    if (/^(Arial|Calibri|Cambria|Courier New)$/i.test(font))
      return [name,'"宋体"','"SimSun"','"Noto Serif SC"',"serif"].join(",");
    if (/楷|kaiti/i.test(font)) return [name,"KaiTi","楷体",'"Noto Serif SC"',"serif"].join(",");
    if (/华文细黑|STXihei/i.test(font)) return [name,"SimHei",'"Microsoft YaHei"','"Noto Sans SC"',"sans-serif"].join(",");
    return [name,/宋|仿宋|serif|simsun|fangsong|times|cambria|楷|kaiti/i.test(font)
      ? '"Noto Serif SC",serif' : '"Noto Sans SC",sans-serif'].join(",");
  };
  function style(span,run,obj) {
    const shift=run.shift||0, size=run.size||obj.size;
    const math=run.kind==="math";
    const ea=run.font||obj.font;
    const embed=font=>globalThis.KeyeDeckFonts?.prefix(font)||"";
    const script=font=>/^monotype corsiva$/i.test(font)?'"Segoe Script","URW Chancery L",':"";
    Object.assign(span.style,{
      color:run.color||obj.color,
      fontSize:size*(shift?.65:1)+"px",
      fontFamily:math?'"STIX Two Math","Cambria Math",serif':
        (run.latin && run.latin!==ea ? embed(run.latin)+JSON.stringify(run.latin)+","+script(run.latin) : "")+
        embed(ea)+(/^monotype corsiva$/i.test(ea)?JSON.stringify(ea)+","+script(ea)+"cursive":family(ea)),
      fontWeight:(run.bold??obj.bold)?"700":"400",fontStyle:!math&&run.italic?"italic":"normal",
      verticalAlign:shift ? size*shift+"px":"baseline",
      textDecoration:[run.underline?"underline":"",run.strike?"line-through":""].join(" ").trim()||"none",
      textTransform:run.caps?"uppercase":"none",
      letterSpacing:run.tracking ? run.tracking+"px":"normal",
    });
    const edge=run.outline,shadow=run.textShadow;
    if(Array.isArray(edge) && /^#[0-9a-f]{6}$/i.test(edge[1]) && Number.isFinite(edge[0])){
      span.style.webkitTextStroke=Math.min(10,Math.max(0,edge[0]))+"px "+edge[1];
      span.style.paintOrder="stroke fill";
    }
    if(Array.isArray(shadow) && shadow.length===5 && /^#[0-9a-f]{6}$/i.test(shadow[3]) &&
        [shadow[0],shadow[1],shadow[2],shadow[4]].every(Number.isFinite)){
      const alpha=Math.round(Math.min(1,Math.max(0,shadow[4]))*255).toString(16).padStart(2,"0");
      span.style.textShadow=shadow.slice(0,3).map(v=>Math.min(200,Math.max(-200,v))+"px").join(" ")+
        " "+shadow[3]+alpha;
    }
  }
  // Use the selected text faces for glyphs but leave stretchy operators and
  // fraction/radical layout to a font with an OpenType MATH table.
  function styleFormula(math, font) {
    if (!math) return;
    if (font === defaultFont || /^(宋体|simsun|times new roman)$/i.test(font)) {
      for (const node of math.querySelectorAll(font === defaultFont ? "mtext,mi,mn" : "mtext"))
        node.style.fontFamily = family(font);
    }
  }
  function nodeFor(run,obj,edit) {
    const span=document.createElement(run.kind==="break"?"br":"span");
    span.dataset.run=run.id;
    span.className="rt-"+run.kind;
    if(run.kind==="break")return span;
    style(span,run,obj);
    if(run.kind==="math"){
      const formula=StudioComponent.officeFormula(run.omml);
      styleFormula(formula, run.font || obj.font);
      span.contentEditable="false";
      span.setAttribute("role","math");
      if(edit)span.title="点击编辑公式";
      if(formula)span.append(formula);
      else span.textContent="□";
    }else span.textContent=run.text;
    return span;
  }
  function populate(body,doc,obj,edit=false) {
    const frag=document.createDocumentFragment();
    const cells=[];
    if(doc.grid){
      const {columns,rows}=doc.grid;
      body.classList.add("rt-grid");
      body.style.gridTemplateColumns=columns.map(n=>"minmax(0,"+n+"fr)").join(" ");
      body.style.gridTemplateRows=rows.map(n=>"minmax(0,"+n+"fr)").join(" ");
      for(const [i,cell] of doc.grid.cells.entries()){
        const box=document.createElement("div"),content=document.createElement("div");
        box.className="rt-cell";box.dataset.cell=i;
        content.className="rt-cell-content";
        content._insets=cell.insets||[0,0,0,0];
        content._alignY=cell.vertical==="middle"?.5:cell.vertical==="bottom"?1:0;
        Object.assign(box.style,{backgroundColor:cell.fill||"transparent",
          borderColor:cell.border||"currentColor",borderLeftWidth:i%columns.length?0:"1px",
          borderTopWidth:i>=columns.length?0:"1px"});
        if(doc.native) {
          const col=i%columns.length,row=Math.floor(i/columns.length);
          box.style.gridColumn=(col+1)+" / span "+Math.max(1,Math.min(columns.length-col,Number.parseInt(cell.colSpan)||1));
          box.style.gridRow=(row+1)+" / span "+Math.max(1,Math.min(rows.length-row,Number.parseInt(cell.rowSpan)||1));
          if(cell.merged)box.style.display="none";
        }
        box.append(content);cells.push(content);frag.append(box);
      }
    }
    const tight=doc.ink && !doc.grid &&
      doc.paragraphs.every(p=>!p.before && !p.after && (!p.inkLine||p.inkLine===(p.linePt||p.line||1)));
    body.classList.toggle("rt-ink",!!tight);
    for(const [number,p] of doc.paragraphs.entries()) {
      const line=document.createElement("div");
      line.dataset.paragraph=p.id;
      if (doc.ink && doc.wrap!==false && p.runs.length && !p.runs.some(r=>r.kind==="break"))
        line.dataset.inkLine="1";
      line.className="ppt-paragraph rt-paragraph";
      // A disproportionately large default font must not set an invisible minimum line height.
      // For mixed-size native text, let each line grow from the runs on
      // that line. A large word near the end should not expand every line.
      const largest=p.runs.reduce((n,r)=>Math.max(n,r.size||obj.size),0)||obj.size;
      const fixedFrame=doc.native && !edit && !obj.richChanged;
      const softBreak=fixedFrame&&p.runs.some(run=>run.kind==="break");
      const endSize=softBreak && Number.isFinite(p.breakEndSize)?Math.max(.01,Math.min(10000,p.breakEndSize)):largest;
      const em=fixedFrame && !p.linePt
        ? p.runs.reduce((n,r)=>r.kind==="text" && (softBreak || r.text?.trim()) && !r.shift
            ? Math.min(n,r.size||obj.size) : n,Math.min(largest,endSize)) : largest;
      const advance=tight?p.inkAdvance:p.linePt;
      Object.assign(line.style,{
        fontSize:em+"px",lineHeight:advance?advance+"px":String(tight?1.06:(p.line||1.15)),
        marginBlock:tight && advance?Math.min(0,(em*1.06-advance)/2)+"px":"0",
        textAlign:p.align||obj.align,paddingTop:(p.before||0)+"px",paddingBottom:(p.after||0)+"px",
        marginLeft:(p.left||0)+"px",marginRight:(p.right||0)+"px",textIndent:(p.indent||0)+"px",
      });
      if(p.bullet && !edit) {
        line.classList.add("rt-bullet");
        line.dataset.bullet=String(p.bullet).slice(0,24);
        line.style.setProperty("--ppt-bullet",p.bulletColor||p.runs[0]?.color||obj.color);
        if(doc.native && p.indent<0){
          line.classList.add("rt-bullet-indent");
          line.style.setProperty("--ppt-bullet-width",-p.indent+"px");
        }
        if(p.bulletFont)line.style.setProperty("--ppt-bullet-family",family(p.bulletFont));
        if(Number.isFinite(p.bulletScale))line.style.setProperty("--ppt-bullet-size",Math.max(.25,Math.min(4,p.bulletScale))+"em");
      }
      if(doc.native){
        if(Number.isFinite(p.tabSize))line.style.tabSize=Math.max(1,Math.min(1000,p.tabSize))+"px";
        if(number===0 || doc.paragraphs[number-1].cell!==p.cell)line.style.paddingTop="0";
        if(number===doc.paragraphs.length-1 || doc.paragraphs[number+1].cell!==p.cell)line.style.paddingBottom="0";
        line.style.whiteSpace=doc.wrap===false?"pre":"pre-wrap";
        if(p.line && !p.linePt)line.style.lineHeight=String(Math.min(24,p.line*1.2));
        if(fixedFrame && !doc.grid && doc.wrap===false && doc.vertical==="top" &&
            !p.linePt && !softBreak && p.line>1.3 && p.line<=4 && p.runs.some(r=>r.kind==="math")){
          // Double spacing is based on the actual fraction/radical height.
          // CSS uses only the text strut when a formula is an inline block.
          line._mathLeading={scale:p.line,base:largest,before:parseFloat(line.style.paddingTop)||0};
          body._mathLeading=true;
        }
      }
      const importedEnd=doc.native&&!edit&&!obj.richChanged&&!doc.grid&&number===doc.paragraphs.length-1;
      if(importedEnd && number>0 && !p.runs.some(r=>r.kind==="math"||r.text)) {
        // A trailing paragraph mark carries insertion formatting. Keep the model
        // and the paragraph index intact, without adding a phantom display line.
        line.style.display="none";
        frag.append(line);
        continue;
      }
      for(const [i,run] of p.runs.entries()){
        if(importedEnd && i>0 && i===p.runs.length-1 && run.kind==="break")continue;
        const piece=nodeFor(run,obj,edit);
        if(softBreak&&run.kind==="break"&&run.size)piece.style.fontSize=run.size+"px";
        if(doc.native&&!edit&&!obj.richChanged&&!doc.grid&&doc.wrap!==false&&run.kind==="text"){
          if(i>0 && i<p.runs.length-1 && /^ {4,}$/.test(run.text))piece.classList.add("rt-blank-run");
          if(run.text.includes("\t") && line.style.tabSize)line.dataset.officeTab=line.style.tabSize;
        }
        line.append(piece);
      }
      if (p.runs.length>1)line.classList.add("rt-mixed");
      if(!line.textContent || line.lastElementChild?.tagName==="BR"){
        const empty=document.createElement("br");empty.dataset.empty="";
        if(softBreak)empty.style.fontSize=endSize+"px";
        line.append(empty);
      }
      (cells[p.cell]||frag).append(line);
    }
    body.replaceChildren(frag);
  }
  function curveText(body,obj) {
    if(body.childElementCount!==1||body.querySelector(".rt-math,br")||
       !["textCurveDown","textCurveUp","textFadeUp","textFadeDown","textWave1","textWave2","textCascadeUp","textCascadeDown"].includes(obj.pptTextWarp))return;
    const runs=[...body.querySelectorAll(".rt-text")];
    const count=Array.from(body.textContent).length;
    if(count<2 || count>180)return;
    body._curveGap=obj.pptTextWarp.startsWith("textFade")?0:.36;
    let i=0;
    for(const run of runs){
      const chars=Array.from(run.textContent);
      run.replaceChildren();
      for(const value of chars){
        const glyph=document.createElement("span");
        glyph.style.display="inline-block";
        glyph.textContent=value;
        const t=i++/(count-1),shape=obj.pptTextWarp;
        if(shape.startsWith("textCascade")){
          const sign=shape==="textCascadeUp"?-1:1;
          glyph.style.transform="translateY("+(sign*.34*(t-.5))+"em) skewY("+(sign*4)+"deg)";
        }else if(shape.startsWith("textFade")){
          const dy=shape==="textFadeUp"?1:-1;
          glyph.style.transform="scaleY("+(.82+.18*t)+") translateY("+(dy*(1-t)*.09)+"em)";
        }else{
          const sign=(shape==="textCurveUp"||shape==="textWave2")?-1:1;
          const dy=sign*(shape.startsWith("textWave")?.18*Math.sin(t*2*Math.PI):.35*(4*t*(1-t)-.5));
          glyph.style.transform="translateY("+dy+"em)";
        }
        run.append(glyph);
      }
    }
  }
  function keepLastGlyph(line,leftInset,rightInset) {
    // A slightly wider fallback font can push the last Chinese glyph or
    // punctuation onto an otherwise empty line. Only borrow the small amount
    // of unused inset within the source frame. Never remove a manual break.
    if(line.dataset.keepGlyph){
      line.style.whiteSpace="pre-wrap";
      line.style.translate="";
      if(line.dataset.keepGlyph==="pair")line.style.width="";
      delete line.dataset.keepGlyph;
    }
    const padding=leftInset+rightInset;
    if(!line.clientWidth || line.clientWidth<100 || !/[\u3400-\u9fff，。；、！？）》」\u201d]$/.test(line.textContent.trimEnd())
        || line.querySelector("br,.rt-math") || line.classList.contains("rt-bullet"))return;
    const style=getComputedStyle(line);
    const leading=parseFloat(style.lineHeight)||20;
    const height=line.offsetHeight-parseFloat(style.paddingTop)-parseFloat(style.paddingBottom);
    const em=parseFloat(style.fontSize)||18;
    // Chinese opening and closing brackets occupy complete em boxes even
    // though the ink leaves room on both edges. With condensed line spacing
    // a second row would otherwise overlap a short centred caption.
    const pair=style.textAlign==="center" && leading<em &&
        /^（[^（）\n]{1,9}）$/.test(line.textContent.trim()) && !parseFloat(style.textIndent);
    if(!pair && (height<1.7*leading || height>2.4*leading))return;
    const wrap=line.style.whiteSpace;
    line.style.whiteSpace="pre";
    const excess=line.scrollWidth-line.clientWidth;
    if(pair && excess>0 && excess<=Math.min(em,padding+em*.5)){
      line.dataset.keepGlyph="pair";
      line.style.width="calc(100% + "+(excess+1)+"px)";
      line.style.translate=(-(excess+1)/2)+"px 0";
      return;
    }
    if(excess<=0 || excess>Math.min(padding,line.clientWidth*.025)){
      line.style.whiteSpace=wrap;
      return;
    }
    line.dataset.keepGlyph="1";
    const shift=style.textAlign==="right" ? Math.min(0,leftInset-excess) : Math.max(0,excess-rightInset);
    if(shift)line.style.translate=-shift+"px 0";
  }
  function fitBlankRuns(line) {
    // Office and HTML measure runs of spaces and tab stops differently.
    // A narrowly wrapped answer slot should not push the closing bracket or
    // unit onto a separate row. Leave all characters and editable runs intact.
    const blanks=line.querySelectorAll(".rt-blank-run");
    const tabs=line.dataset.officeTab;
    if(!tabs&&!blanks.length)return;
    if(tabs)line.style.tabSize=tabs;
    for(const span of blanks)span.style.wordSpacing="";
    const style=getComputedStyle(line);
    const leading=parseFloat(style.lineHeight)||18;
    const height=()=>line.offsetHeight-(parseFloat(style.paddingTop)||0)-(parseFloat(style.paddingBottom)||0);
    if(height()<leading*1.6 || line.querySelector("br") || line.clientWidth<1)return;
    const adjust=f=>{
      if(tabs)line.style.tabSize=parseFloat(tabs)*(1-.50*f)+"px";
      for(const span of blanks)span.style.wordSpacing=(-.34*f)+"em";
    };
    const remaining=()=>height()<leading*1.55 && line.scrollWidth<=line.clientWidth+1;
    // Tab stops are discrete. A smaller stop can also add a stop, so
    // shrinking them is not monotonic like a run of ordinary spaces.
    if(tabs){
      for(let i=1;i<=12;i++){
        adjust(i/12);
        if(remaining())return;
      }
      adjust(0);
      return;
    }
    adjust(1);
    if(!remaining()){adjust(0);return;}
    let lo=0,hi=1;
    for(let i=0;i<6;i++){
      const middle=(lo+hi)/2;
      adjust(middle);
      if(remaining())hi=middle;else lo=middle;
    }
    adjust(hi);
  }
  function fit(body) {
    const face=body.parentElement;
    if(!face || !face.isConnected || !face.clientWidth || !face.clientHeight)return;
    if(body.classList.contains("rt-grid")){
      for(const content of body.querySelectorAll(".rt-cell-content"))fit(content);
      return;
    }
    const [l,t,r,b]=body._insets||[0,0,0,0];
    const width=Math.max(1,face.clientWidth-l-r),height=Math.max(1,face.clientHeight-t-b);
    // Let a tight WPS ink rectangle borrow the small amount of width needed for glyph side bearings.
    // Do not measure in screen pixels: the parent may be a rotated thumbnail or a zoomed stage.
    body.style.minHeight="";
    body._extraLeft=0;
    body.style.width=width+"px";
    if(body._wordArt && body.childElementCount===1) {
      const line=body.firstElementChild;
      Object.assign(line.style,{whiteSpace:"pre",lineHeight:String(1+(body._curveGap||0)),textAlign:"left",width:"max-content"});
      const sx=Math.min(12,width/Math.max(1,line.offsetWidth));
      const sy=Math.min(12,height/Math.max(1,line.offsetHeight));
      Object.assign(body.style,{left:l+"px",top:t+"px",width:line.offsetWidth+"px",transform:"scale("+sx+","+sy+")"});
      const edge=body._extrusion;
      if(Array.isArray(edge)&&Number.isFinite(edge[0])&&Number.isFinite(edge[1])&&/^#[0-9a-f]{6}$/i.test(edge[2])){
        const x=Math.max(-24,Math.min(24,edge[0])),y=Math.max(-24,Math.min(24,edge[1]));
        const layers=Math.min(18,Math.ceil(Math.hypot(x,y)));
        body.style.textShadow=Array.from({length:layers},(_,i)=>{
          const f=(i+1)/layers;
          return (x*f/sx)+"px "+(y*f/sy)+"px 0 "+edge[2];
        }).join(",");
      }
      body.dataset.scale=String(Math.min(sx,sy));
      return;
    }
    if(body._inlineEquation && body._fixedPresentation && !body.style.writingMode && body.childElementCount===1){
      // Office can use a tighter math font than the browser. Keep an
      // operator and its fractions on one baseline when they form one
      // short equation. Never change the editable point sizes or OMML.
      const line=body.firstElementChild;
      line.style.whiteSpace="pre";
      const natural=line.scrollWidth;
      const scale=width/(natural+1);
      if(natural>width+1 && scale>=.72 && line.offsetHeight*scale<=height*1.1){
        const top=t+(height-line.offsetHeight*scale)*(body._alignY||0);
        Object.assign(body.style,{left:l+"px",top:top+"px",width:(natural+1)+"px",transform:"scale("+scale+")"});
        body.dataset.scale=String(scale);
        return;
      }
      line.style.whiteSpace="pre-wrap";
    }
    if(body._mathLeading && body._fixedPresentation && !body.style.writingMode){
      for(const line of body.children){
        if(!line._mathLeading)continue;
        const {scale,base,before}=line._mathLeading;
        let h=0;
        for(const math of line.querySelectorAll(".rt-math"))h=Math.max(h,math.offsetHeight);
        const extra=Math.max(0,Math.min(h*1.08,base*3)-base*1.2)*scale;
        line.style.paddingTop=(before+extra)+"px";
      }
    }
    // A final punctuation mark wrapping onto a line of its own must not silently consume
    // paragraph spacing. Preserve a one-line ink crop if its natural width is close.
    const singles=[...body.querySelectorAll("[data-ink-line]")];
    for(const p of singles)p.style.whiteSpace="pre";
    const multi=singles.filter(p=>p.scrollWidth>p.clientWidth*1.18);
    for(const p of multi)p.style.whiteSpace="";
    if(body._fixedPresentation && body._wrapPresentation && !body.style.writingMode)
      for(const p of body.querySelectorAll(".rt-paragraph[data-office-tab],.rt-paragraph:has(.rt-blank-run)"))fitBlankRuns(p);
    if(body._fixedPresentation && body._wrapPresentation && body.childElementCount>1 && !body.style.writingMode)
      for(const p of body.children)keepLastGlyph(p,l,r);
    if(body.style.writingMode)body.style.height=height+"px";
    if(body._fixedPresentation && !body._respectInk && !body.style.writingMode && body.childElementCount===1 && body._wrapPresentation) {
      const line=body.firstElementChild;
      const style=getComputedStyle(line),em=parseFloat(style.fontSize)||18;
      const leading=parseFloat(style.lineHeight)||em*1.2;
      // Source boxes that fit just one line may have sub-glyph rounding differences.
      // Preserve a short label, while allowing longer body text to wrap normally.
      const singleLimit=line.querySelector(".rt-math")?2.15:1.8;
      if(height<=leading*singleLimit && !line.querySelector("br")) {
        line.style.whiteSpace="pre";
        const over=line.scrollWidth-line.clientWidth;
        const slack=body._shortLegacy?Math.max(1,width*.02):Math.max(em*1.25,width*.085);
        if(over>slack)line.style.whiteSpace="pre-wrap";
      }
    }
    if(body._fixedPresentation && !body._respectInk && !body._shortLegacy && body._wrapPresentation && !body.style.writingMode &&
        body.scrollHeight>height*1.04 && width>30) {
      // Browser font advances and Office side bearings differ by a few points.
      // Borrow only the minimal width that avoids a single unintended wrap.
      const before=body.scrollHeight,first=body.firstElementChild;
      const em=first?(parseFloat(getComputedStyle(first).fontSize)||18):18;
      // A long, multi-line paragraph in a binary presentation uses a fixed
      // column. Single-row labels can still borrow slightly wider bearings.
      const column=body._legacy && body.childElementCount>1 &&
          first.offsetHeight>2.4*(parseFloat(getComputedStyle(first).lineHeight)||em*1.2);
      const room=Math.min(width*.11,column ? l+r : Math.max(l+r,em*1.25));
      const measure=extra=>{body.style.width=(width+extra)+"px";return body.scrollHeight;};
      const shorter=measure(room);
      if(shorter+em*.5<before && Math.abs(shorter-height)<Math.abs(before-height)+em*.22) {
        let lo=0,hi=room;
        for(let i=0;i<6;i++){
          const x=(lo+hi)/2;
          if(measure(x)<=shorter+.5)hi=x;else lo=x;
        }
        measure(hi);
        const align=first?getComputedStyle(first).textAlign:"left";
        body._extraLeft=align==="right"?hi:align==="center"?hi/2:0;
      } else {
        measure(0);
        body._extraLeft=0;
      }
    }
    if(body._fixedPresentation && body._wrapPresentation && !body.style.writingMode &&
       body.childElementCount===1 && body._legacy && !body._respectInk && r>0 &&
       /[，。！？；]/.test(body.textContent) && !body.querySelector("br,.rt-math")){
      // Office can let punctuation hang into the right inset. Reclaim only
      // this inset if a long paragraph otherwise ends in a very short line.
      const p=body.firstElementChild,em=parseFloat(getComputedStyle(p).fontSize)||18;
      const before=body.scrollHeight;
      if(before>=3*em && p.style.whiteSpace!=="pre"){
        const range=document.createRange();
        range.selectNodeContents(p);
        const rects=Array.from(range.getClientRects()).filter(q=>q.width>0);
        const last=rects.at(-1);
        const tail=last?rects.filter(q=>Math.abs(q.bottom-last.bottom)<last.height/2)
            .reduce((n,q)=>Math.max(n,q.width),0):Infinity;
        if(tail<p.getBoundingClientRect().width*.32){
          const previous=body.style.width;
          body.style.width=(width+Math.min(r,em*.45))+"px";
          if(body.scrollHeight>=before-em*.5)body.style.width=previous;
        }
      }
    }
    const fits=s=>{
      body.style.width=width/s+"px";
      return body.scrollWidth*s<=width+.55 && body.offsetHeight*s<=height+.55;
    };
    let scale=1;
    // An imported frame can deliberately extend beyond its nominal dimensions.
    // Respect PowerPoint's original overflow. User edits still use normal fitting.
    if(!body._fixedPresentation && !fits(1)){
      let lo=.01,hi=1;
      for(let i=0;i<10;i++){
        const mid=(lo+hi)/2;
        if(fits(mid))lo=mid;else hi=mid;
      }
      scale=lo;fits(scale);
    }
    if(body.classList.contains("rt-ink"))body.style.minHeight=height/scale+"px";
    const delta=height-body.offsetHeight*scale;
    const top=t+(body._fixedPresentation?delta:Math.max(0,delta))*(body._alignY||0);
    Object.assign(body.style,{left:(l-(body._extraLeft||0))+"px",top:top+"px",transform:"scale("+scale+")"});
    body.dataset.scale=String(scale);
  }
  function mount(face,obj,doc=obj.richText,edit=false) {
    const body=document.createElement("div");
    body.className="rt-body";
    body._insets=doc.insets||[0,0,0,0];
    if(doc.native) {
      body.classList.add("rt-presentation");
      body._fixedPresentation=!obj.richChanged && !edit && !doc.grid && !doc.fit;
      body._wrapPresentation=doc.wrap!==false;
      body._wordArt=!!obj.pptWordArt && !obj.richChanged && !edit;
      body._extrusion=obj.pptExtrusion;
      if(body._fixedPresentation && body._wrapPresentation && doc.paragraphs.length===1 &&
          !doc.paragraphs[0].bullet && obj.h<=3*obj.size){
        const runs=doc.paragraphs[0].runs;
        body._inlineEquation=runs.filter(r=>r.kind==="math").length>1 &&
          runs.every(r=>r.kind==="math" || (r.kind==="text" && /^[ \u00a0=+−\-*/<>≤≥≈≠±×÷∝∶∼()（）]+$/u.test(r.text)));
      }
      if(doc.columns>1) {
        body.style.columnCount=Math.min(16,Math.trunc(doc.columns));
        body.style.columnGap=(Number(doc.gap)||0)+"px";
      }
      // Small legacy labels can deliberately break between glyphs. For a
      // spaced expression keep the usual single-row fit to protect formulas.
      const compactLegacy=doc.legacyLayout && !/\s/.test(obj.text.trim());
      body._legacy=!!doc.legacyLayout;
      // A shallow callout can fit only one line. Permit a closing quote to
      // use its inset, while keeping the normal wrapping of taller shapes.
      const shallow=doc.shapeRegion && obj.w>5*obj.h && obj.h<3*obj.size;
      body._respectInk=(!!doc.shapeRegion && !shallow) || (compactLegacy && obj.w<=5*obj.size);
      body._shortLegacy=!!compactLegacy && obj.w<=8*obj.size;
      if(["eaVert","vert","vert270","wordArtVert","wordArtVertRtl","mongolianVert"].includes(doc.writing)) {
        body.style.writingMode=doc.writing==="mongolianVert"?"vertical-lr":"vertical-rl";
        if(["eaVert","wordArtVert","wordArtVertRtl"].includes(doc.writing))body.style.textOrientation="upright";
      }
    }
    body._alignY=doc.vertical==="middle"?.5:doc.vertical==="bottom"?1:0;
    body.style.whiteSpace=doc.wrap===false?"pre":"pre-wrap";
    face.classList.add("rt-host");
    face.style.backgroundColor=obj.fill;
    face.style.color=obj.color;
    populate(body,doc,obj,edit);
    if(!edit && !obj.richChanged && obj.pptTextWarp)curveText(body,obj);
    face.replaceChildren(body);
    const update=()=>{if(body.parentNode===face)fit(body);};
    queueMicrotask(()=>{
      update();
      if (document.fonts?.status==="loading")document.fonts.ready.then(update);
    });
    if(edit)update();
    return body;
  }
  function splitForMotion(content,unit) {
    if(unit==="paragraph")return [...content.querySelectorAll(".rt-paragraph")];
    const result=[];
    const segmenter=new Intl.Segmenter("zh",{granularity:unit==="word"?"word":"grapheme"});
    for(const run of content.querySelectorAll("[data-run]")){
      if(run.matches("br"))continue;
      if(run.matches(".rt-math")){result.push(run);continue;}
      const text=run.textContent;
      run.replaceChildren();
      for(const {segment} of segmenter.segment(text)){
        if(!segment.trim())run.append(segment);
        else{
          const piece=document.createElement("span");
          piece.style.display="inline-block";
          piece.textContent=segment;
          run.append(piece);
          result.push(piece);
          if(result.length>500)return [];
        }
      }
    }
    return result;
  }
  return {ns,id,create,defaultFont,family,styleFormula,style,populate,mount,fit,splitForMotion};
})();
