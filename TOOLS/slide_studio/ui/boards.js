"use strict";

// Boards use their own order and ink session. No board is ever inserted into deck.order.
function boardSheet(board) {
  return {background:"#ffffff",steps:[],order:board.order,elements:board.elements};
}

function createPresentationBoards(deck, stage, changeMode, blocked) {
  const sheets=(deck.boards || []).map(b=>({...boardSheet(b),width:b.width||deck.width,height:b.height||deck.height}));
  const book={width:deck.width,height:deck.height,slides:sheets};
  const ink=createPresenterInk(book,()=>{}, "#202428");
  const create=(tag,cls)=>Object.assign(document.createElement(tag),{className:cls});
  function control(label,cls,action){
    const button=create("button",cls);
    button.type="button";
    button.setAttribute("aria-label",label);
    button.onclick=()=>{if(!blocked())action();};
    return button;
  }
  function icon(button,paths){
    button.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round">'+paths+'</svg>';
    return button;
  }
  const pane=create("section","board-pane"),view=create("div","board-space"),canvas=create("div",""),
    status=create("span","board-count");
  pane.setAttribute("aria-label","黑板");
  status.setAttribute("aria-live","polite");
  let index=0, active=false, added=false, firstVisit=true, focusSide;
  view.append(canvas);
  pane.append(view);
  pane.inert=true;
  stage.append(pane);

  // Each edge has its own controls, but both address the same sheet and ink session.
  function createSide(side){
    const group=create("nav","board-side board-side-"+side);
    group.setAttribute("aria-label",side==="left"?"左侧黑板控制":"右侧黑板控制");
    const rail=create("div","board-rail"),list=create("div","board-pages");
    const add=icon(control("添加黑板","board-add",()=>append(true)),'<path d="M5 12h14M12 5v14"/>');
    const up=icon(control("上一块黑板","board-up",()=>go(index-1)),'<path d="M6 15l6-6 6 6"/>');
    const down=icon(control("下一块黑板","board-down",()=>go(index+1)),'<path d="M6 9l6 6 6-6"/>');
    const toggle=value=>{focusSide=side;changeMode(value);};
    const enter=icon(control("打开黑板","board-tab board-enter",()=>toggle(true)),
      '<rect x="2" y="4" width="20" height="14" rx="2"/><path d="M6 14l3-4 3 2 4-5M8 21h8M12 18v3M16 15h3"/>');
    const back=icon(control("返回幻灯片","board-tab board-back",()=>toggle(false)),
      '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M10 9l5 3-5 3z" fill="currentColor"/>');
    rail.append(add,up,list,down);
    rail.addEventListener("wheel",e=>e.stopPropagation());
    group.append(rail,back);
    stage.append(group);
    return {enter,back,add,up,down,list};
  }
  const sides={left:createSide("left"),right:createSide("right")};
  function entry(side){return sides[side].enter;}
  function append(explicit){
    if(sheets.length>=2000)return;
    sheets.push({...boardSheet({order:[],elements:{}}),width:view.clientWidth,height:view.clientHeight});
    if(explicit)added=true;
    go(sheets.length-1,true);
  }
  function centerCurrent(){
    for(const {list} of Object.values(sides)){
      const item=list.children[index];
      list.scrollTop=item.offsetTop-(list.clientHeight-item.offsetHeight)/2;
    }
  }
  function syncList(){
    for(const {list,up,down,add} of Object.values(sides)){
      while(list.children.length<sheets.length){
        const i=list.children.length;
        const b=control("黑板 "+(i+1),"board-number",()=>go(i));
        b.textContent=String(i+1);
        if(i>=999)b.classList.add("board-large-number");
        list.append(b);
      }
      list.querySelector("[aria-current]")?.removeAttribute("aria-current");
      const item=list.children[index];
      item.setAttribute("aria-current","page");
      if(list.contains(document.activeElement))item.focus({preventScroll:true});
      up.disabled=index===0;
      down.disabled=index===sheets.length-1;
      add.disabled=sheets.length>=2000;
    }
    centerCurrent();
    const count=(index+1)+" / "+sheets.length;
    presenterIcon(status,"board","黑板 "+count).append(count);
  }
  function go(next,force=false){
    if(!active || next<0 || next>=sheets.length || (!force && next===index))return;
    ink.end();
    ink.closeSettings();
    index=next;
    const scale=layout();
    Classpage.mount(canvas,book,sheets[index]);
    canvas.style.transform="scale("+scale+")";
    ink.mount(canvas,index,scale);
    syncList();
  }
  // Preserve the geometry of saved ink but extend the writing area to all four edges.
  function layout(){
    const sheet=sheets[index],w=view.clientWidth,h=view.clientHeight;
    const scale=Math.min(w/sheet.width,h/sheet.height);
    book.width=w/scale;
    book.height=h/scale;
    return scale;
  }
  function resize(){
    if(!active || !view.clientWidth || !view.clientHeight)return;
    ink.end();
    const scale=layout();
    canvas.style.width=book.width+"px";
    canvas.style.height=book.height+"px";
    canvas.style.transform="scale("+scale+")";
    ink.resize(scale);
    centerCurrent();
  }
  canvas.addEventListener("pointerdown",e=>{
    if(e.button!==0 || !e.isPrimary || !ink.enabled)return;
    sheets[index].width=book.width;
    sheets[index].height=book.height;
  },true);
  function setActive(value){
    active=value;
    pane.inert=!value;
    stage.classList.toggle("board-active",value);
    if(value){
      if(!sheets.length)append(false);
      else go(index,true);
      if(firstVisit) {
        ink.select("pen");
        firstVisit=false;
      }
      sides[focusSide].back.focus({preventScroll:true});
    }else{
      ink.end();
      ink.closeSettings();
      sides[focusSide].enter.focus({preventScroll:true});
    }
  }
  function edits(){
    const changes=ink.edits(true);
    if(!added && !changes.length)return [];
    const next=sheets.slice();
    for(const edit of changes)next[edit.path[1]]=edit.value;
    return [{path:["boards"],value:next.map(({width,height,order,elements})=>({width,height,order,elements}))}];
  }
  return {canvas,status,ink,entry,resize,setActive,edits,
    dispose(){ink.end();},
    get active(){return active;},get dirty(){return added||ink.dirty;},
    get number(){return index+1;},move(delta){go(index+delta);}};
}
