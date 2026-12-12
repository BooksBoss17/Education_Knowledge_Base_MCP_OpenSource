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
    button.title=label;
    button.setAttribute("aria-label",label);
    button.onclick=()=>{if(!blocked())action();};
    return button;
  }
  function icon(button,paths){
    button.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round">'+paths+'</svg>';
    return button;
  }
  const enter=icon(control("打开黑板","board-tab board-enter",()=>changeMode(true)),
    '<rect x="2" y="4" width="20" height="14" rx="2"/><path d="M6 14l3-4 3 2 4-5M8 21h8M12 18v3M16 15h3"/>');
  const back=icon(control("返回幻灯片","board-tab board-back",()=>changeMode(false)),
    '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M10 9l5 3-5 3z" fill="currentColor"/>');
  const pane=create("section","board-pane"),view=create("div","board-space"),canvas=create("div",""),
    rail=create("nav","board-rail"),list=create("div","board-pages"),status=create("span","board-count");
  pane.setAttribute("aria-label","黑板");
  rail.setAttribute("aria-label","切换黑板");
  status.setAttribute("aria-live","polite");
  let index=0, active=false, added=false;
  const add=icon(control("添加黑板","board-add",()=>append(true)),'<path d="M5 12h14M12 5v14"/>');
  const up=icon(control("上一块黑板","board-up",()=>go(index-1)),'<path d="M6 15l6-6 6 6"/>');
  const down=icon(control("下一块黑板","board-down",()=>go(index+1)),'<path d="M6 9l6 6 6-6"/>');
  view.append(canvas);
  rail.append(add,up,list,down);
  pane.append(view,rail,back);
  pane.inert=true;
  stage.append(enter,pane);
  // Scroll a long list without consuming wheel gestures outside the rail.
  rail.addEventListener("wheel",e=>e.stopPropagation());
  function append(explicit){
    if(sheets.length>=2000)return;
    sheets.push({...boardSheet({order:[],elements:{}}),width:view.clientWidth,height:view.clientHeight});
    if(explicit)added=true;
    go(sheets.length-1,true);
  }
  function syncList(){
    while(list.children.length<sheets.length){
      const i=list.children.length;
      const b=control("黑板 "+(i+1),"board-number",()=>go(i));
      b.textContent=String(i+1);
      list.append(b);
    }
    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
    const item=list.children[index];
    item.setAttribute("aria-current","page");
    list.scrollTop=item.offsetTop-(list.clientHeight-item.offsetHeight)/2;
    up.disabled=index===0;
    down.disabled=index===sheets.length-1;
    add.disabled=sheets.length>=2000;
    status.textContent="黑板 "+(index+1)+" / "+sheets.length;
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
  }
  canvas.addEventListener("pointerdown",e=>{
    if(e.button!==0 || !e.isPrimary || !ink.enabled)return;
    sheets[index].width=book.width;
    sheets[index].height=book.height;
  },true);
  function setActive(value){
    active=value;
    pane.inert=!value;
    enter.disabled=value;
    stage.classList.toggle("board-active",value);
    if(value){
      if(!sheets.length)append(false);
      else go(index,true);
      if(!ink.enabled)ink.select("pen");
      back.focus({preventScroll:true});
    }else{
      ink.end();
      ink.closeSettings();
      enter.focus({preventScroll:true});
    }
  }
  function edits(){
    const changes=ink.edits(true);
    if(!added && !changes.length)return [];
    const next=sheets.slice();
    for(const edit of changes)next[edit.path[1]]=edit.value;
    return [{path:["boards"],value:next.map(({width,height,order,elements})=>({width,height,order,elements}))}];
  }
  return {canvas,status,ink,resize,setActive,edits,
    dispose(){ink.end();},
    get active(){return active;},get dirty(){return added||ink.dirty;},
    get number(){return index+1;},move(delta){go(index+delta);}};
}
