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
  const family = (font) => {
    if (!font || ["system-ui","serif","sans-serif","monospace"].includes(font)) return font || "system-ui";
    const name = JSON.stringify(font);
    if (/^(宋体|simsun)$/i.test(font)) return '"宋体","SimSun","Songti SC","Noto Serif SC",serif';
    if (/^times new roman$/i.test(font)) return '"Times New Roman",Times,"宋体","SimSun","Noto Serif SC",serif';
    if (/楷|kaiti/i.test(font)) return [name,"KaiTi","楷体",'"Noto Serif SC"',"serif"].join(",");
    if (/华文细黑|STXihei/i.test(font)) return [name,"SimHei",'"Microsoft YaHei"','"Noto Sans SC"',"sans-serif"].join(",");
    return [name,/宋|仿宋|serif|simsun|fangsong|times|cambria|楷|kaiti/i.test(font)
      ? '"Noto Serif SC",serif' : '"Noto Sans SC",sans-serif'].join(",");
  };
  function style(span,run,obj) {
    const shift=run.shift||0, size=run.size||obj.size;
    const math=run.kind==="math";
    const ea=run.font||obj.font;
    Object.assign(span.style,{
      color:run.color||obj.color,
      fontSize:size*(shift?.65:1)+"px",
      fontFamily:math?'"Cambria Math","STIX Two Math",serif':
        (run.latin && run.latin!==ea ? JSON.stringify(run.latin)+"," : "")+family(ea),
      fontWeight:(run.bold??obj.bold)?"700":"400",fontStyle:!math&&run.italic?"italic":"normal",
      verticalAlign:shift ? size*shift+"px":"baseline",
      textDecoration:run.underline?"underline":"none",
      letterSpacing:run.tracking ? run.tracking+"px":"normal",
    });
  }
  function nodeFor(run,obj,edit) {
    const span=document.createElement(run.kind==="break"?"br":"span");
    span.dataset.run=run.id;
    span.className="rt-"+run.kind;
    if(run.kind==="break")return span;
    style(span,run,obj);
    if(run.kind==="math"){
      const formula=StudioComponent.officeFormula(run.omml);
      if(formula && /^(宋体|simsun|times new roman)$/i.test(run.font||obj.font))
        for(const t of formula.querySelectorAll("mtext"))t.style.fontFamily=family(run.font||obj.font);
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
        box.append(content);cells.push(content);frag.append(box);
      }
    }
    const tight=doc.ink && !doc.grid &&
      doc.paragraphs.every(p=>!p.before && !p.after && (!p.inkLine||p.inkLine===(p.linePt||p.line||1)));
    body.classList.toggle("rt-ink",!!tight);
    for(const p of doc.paragraphs) {
      const line=document.createElement("div");
      line.dataset.paragraph=p.id;
      if (doc.ink && doc.wrap!==false && p.runs.length && !p.runs.some(r=>r.kind==="break"))
        line.dataset.inkLine="1";
      line.className="ppt-paragraph rt-paragraph";
      // A disproportionately large default font must not set an invisible minimum line height.
      const em=p.runs.reduce((n,r)=>Math.max(n,r.size||obj.size),0)||obj.size;
      const advance=tight?p.inkAdvance:p.linePt;
      Object.assign(line.style,{
        fontSize:em+"px",lineHeight:advance?advance+"px":String(tight?1.06:(p.line||1.15)),
        marginBlock:tight && advance?Math.min(0,(em*1.06-advance)/2)+"px":"0",
        textAlign:p.align||obj.align,paddingTop:(p.before||0)+"px",paddingBottom:(p.after||0)+"px",
        marginLeft:(p.left||0)+"px",marginRight:(p.right||0)+"px",textIndent:(p.indent||0)+"px",
      });
      for(const run of p.runs)line.append(nodeFor(run,obj,edit));
      if (p.runs.length>1)line.classList.add("rt-mixed");
      if(!line.textContent || line.lastElementChild?.tagName==="BR"){
        const empty=document.createElement("br");empty.dataset.empty="";line.append(empty);
      }
      (cells[p.cell]||frag).append(line);
    }
    body.replaceChildren(frag);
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
    body.style.width=width+"px";
    // A final punctuation mark wrapping onto a line of its own must not silently consume
    // paragraph spacing. Preserve a one-line ink crop if its natural width is close.
    const singles=[...body.querySelectorAll("[data-ink-line]")];
    for(const p of singles)p.style.whiteSpace="pre";
    const multi=singles.filter(p=>p.scrollWidth>p.clientWidth*1.18);
    for(const p of multi)p.style.whiteSpace="";
    const fits=s=>{
      body.style.width=width/s+"px";
      return body.scrollWidth*s<=width+.55 && body.offsetHeight*s<=height+.55;
    };
    let scale=1;
    if(!fits(1)){
      let lo=.01,hi=1;
      for(let i=0;i<10;i++){
        const mid=(lo+hi)/2;
        if(fits(mid))lo=mid;else hi=mid;
      }
      scale=lo;fits(scale);
    }
    if(body.classList.contains("rt-ink"))body.style.minHeight=height/scale+"px";
    const top=t+Math.max(0,height-body.offsetHeight*scale)*(body._alignY||0);
    Object.assign(body.style,{left:l+"px",top:top+"px",transform:"scale("+scale+")"});
    body.dataset.scale=String(scale);
  }
  function mount(face,obj,doc=obj.richText,edit=false) {
    const body=document.createElement("div");
    body.className="rt-body";
    body._insets=doc.insets||[0,0,0,0];
    body._alignY=doc.vertical==="middle"?.5:doc.vertical==="bottom"?1:0;
    body.style.whiteSpace=doc.wrap===false?"pre":"pre-wrap";
    face.classList.add("rt-host");
    face.style.backgroundColor=obj.fill;
    face.style.color=obj.color;
    populate(body,doc,obj,edit);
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
  return {ns,id,create,family,style,populate,mount,fit,splitForMotion};
})();
