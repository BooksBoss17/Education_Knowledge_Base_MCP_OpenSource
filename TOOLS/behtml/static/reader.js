(() => {
'use strict'
const cfg=JSON.parse(document.getElementById('settings').textContent)
const app=document.getElementById('app')
const el=(tag,cls,txt)=>{const o=document.createElement(tag);if(cls)o.className=cls;if(txt!=null)o.textContent=txt;return o}
const button=(txt,fn,cls)=>{const b=el('button',cls,txt);b.type='button';b.onclick=fn;return b}
const head=el('header','head')
const brand=el('span','brand','教育知识库')
const mark=el('i','mark','阅')
const title=el('h1','title',cfg.mode==='library'?'资料阅读':cfg.title)
head.append(mark,brand,title)
const actions=el('div','actions');head.append(actions)
const note=el('div','notice')
note.setAttribute('role','status')
note.hidden=true
app.prepend(head);head.after(note)
const say=txt=>{note.hidden=!txt;note.textContent=txt||''}
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms))
async function api(action,args={}){
 const r=await fetch('access',{method:'POST',headers:{'X-Reading':'1','Content-Type':'application/json'},body:JSON.stringify({action,...args}),cache:'no-store'})
 const data=await r.json()
 if(!r.ok)throw Error(data.error||'阅读入口已过期，请重新打开。')
 return data
}
let opening=0
async function jump(version,page=1,role=''){
 const run=++opening
 try{
  if(role==='stem')say('正在核对原卷与题干…')
  let v=await api('open',{version,page,role})
  if(run!==opening)return
  if(!v.url&&!['submitting','running','queued'].includes(v.state)){
   say(v.problem?'当前版式不可用。'+v.problem:'需要生成一份本机阅读副本，原件不会改变。')
   const large=['office','worker','timeout','limit'].includes(v.problem)
   if(large)say('普通排版未完成，可申请较高内存额度后再试。')
   note.append(button(large?'大文档重试':'生成预览',async()=>{
    if(run!==opening)return
    try{
     say('正在登记…')
     const z=await api('prepare',{version,page,large})
     if(z.url){location.assign(z.url);return}
     if(['failed','pending'].includes(z.state))say(z.problem||'正在等待资源，请稍后再试。')
     else jump(version,page,role)
    }catch(e){say(e.message)}
   },'primary'))
   return
  }
  for(let attempt=0;!v.url&&attempt<150&&run===opening;attempt++){
   if(!['submitting','running','queued'].includes(v.state)){say(v.problem||'生成中断，请稍后重新打开。');return}
   say('正在准备固定版式，切换资料后后台仍会继续。')
   await pause(Math.min(5000,1400+200*attempt));v=await api('open',{version,page,role})
  }
  if(run===opening){if(v.url)location.assign(v.url);else say('任务仍在进行，稍后重新打开即可。')}
 }catch(e){say(e.message)}
}
async function openQ(id,version){
 try{
  const r=await api('card',{question:id,version})
  location.assign(r.url)
 }catch(e){say(e.message)}
}
if(!cfg.offline&&cfg.mode!=='library'&&history.length>1)actions.append(button('返回',()=>history.back()))
let currentPosition=()=>({})
function copyReference(){
 const btn=button('复制引用',async()=>{
  try{
   const {reference}=await api('cite',currentPosition())
   try{await navigator.clipboard.writeText(reference)}
   catch(_){window.prompt('复制资料引用，粘贴给同一教学空间的助手',reference);return}
   btn.textContent='已复制'
   setTimeout(()=>{btn.textContent='复制引用'},1800)
  }catch(e){say(e.message)}
 })
 btn.title='供同一教学空间的助手使用，不含原件或阅读链接'
 actions.append(btn)
}
if(!cfg.offline&&cfg.can_cite)copyReference()
const categories={'':'全部资料',textbooks:'教材',papers:'试卷与讲义',questions:'题库',notes:'知识清单',slides:'课件',lesson_plans:'教案',curriculum:'课标与教研',videos:'教学视频'}
function catalog(onlyQuestions,version){
 const shell=el('main','library'+(onlyQuestions?' narrow':''))
 const nav=el('nav','cats')
 const right=el('section','desk'),top=el('div','tool'),controls=el('form','search')
 const search=el('input');search.type='search';search.setAttribute('aria-label','搜索')
 const submit=el('button','primary','查找');submit.type='submit'
 const extra=el('div','options'),kind=el('input'),tag=el('input')
 kind.placeholder='题型，例如单选';kind.setAttribute('aria-label','题型')
 tag.placeholder='完整标签路径或上级路径';tag.setAttribute('aria-label','标签路径')
 extra.append(kind,tag);controls.append(search,submit)
 const table=el('div','list'),count=el('div','count')
 count.setAttribute('aria-live','polite')
 const pager=el('div','pager')
 const before=button('上一页',()=>load(Math.max(0,offset-size()))),after=button('下一页',()=>load(next))
 const current=el('span','current')
 pager.append(before,current,after)
 top.append(el('h2'),controls);right.append(top,extra,count,table,pager)
 if(!onlyQuestions)shell.append(nav)
 shell.append(right)
 let category=onlyQuestions?'questions':'',offset=0,next=null,epoch=0
 function size(){return category==='questions'?20:24}
 for(const [key,label]of Object.entries(categories)){
  const b=button(label,()=>{category=key;search.value='';tag.value='';kind.value='';load(0)})
  b.dataset.cat=key;nav.append(b)
 }
 controls.onsubmit=e=>{e.preventDefault();load(0)}
 for(const field of [kind,tag])field.onchange=()=>load(0)
 async function load(index){
  const n=++epoch
  ++opening;say('')
  const q=category==='questions'
  nav.querySelectorAll('button').forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.cat===category)))
  top.querySelector('h2').textContent=onlyQuestions&&version?'本卷题目':categories[category]
  search.placeholder=q?'题干关键词或 11 位题号':'按文件名查找'
  extra.hidden=!q||cfg.view==='stem'
  count.textContent='正在读取…';before.disabled=after.disabled=true
  try{
   const result=await api(q?'questions':'list',{category,query:search.value.trim(),version,tag:tag.value.trim(),kind:kind.value.trim(),offset:index})
   if(epoch!==n)return
   offset=result.offset;next=result.next_offset
   current.textContent=(result.total?Math.floor(offset/size())+1:0)+' / '+Math.ceil(result.total/size())
   count.textContent='共 '+result.total+(q?' 道题':' 份资料')
   before.disabled=!offset;after.disabled=next==null;pager.hidden=result.total<=size()
   table.replaceChildren()
   if(!result.rows.length)table.append(el('p','empty','此处暂无可读内容'))
   for(const a of result.rows){
    const row=button('',q?()=>openQ(a.question_id,version):()=>jump(a.version_id),'row')
    const icon=el('span','format',q?a.kind:a.format.toUpperCase());icon.dataset.type=q?'q':a.format
    const body=el('div','body')
    body.append(el('strong','filename',q?a.excerpt:a.name))
    if(q)body.append(el('small','',a.question_id+(a.tags?.length?'　'+a.tags[0]:'')))
    else {
     let tags=a.categories.map(k=>categories[k]).join(' · ')
     if(!Object.hasOwn(categories,a.folder))tags+='　'+a.folder
     if(a.slides)tags+='　'+a.slides+' 页'
     if(a.sections)tags+='　'+a.sections+' 节'
     const state={absent:'首次打开时准备',failed:'需重试',queued:'已排队',pending:'待接续',running:'生成中',submitting:'登记中'}[a.state]
     if(state)tags+='　'+state
     body.append(el('small','',tags))
    }
    row.append(icon,body,el('span','arrow','›'));table.append(row)
   }
   if(!onlyQuestions)window.scrollTo(0,0)
  }catch(e){count.textContent='';table.replaceChildren();say(e.message)}
 }
 load(0);return shell
}
if(cfg.mode==='library'){
 app.append(catalog(cfg.view==='stem'))
}else if(cfg.mode==='card'){
 for(const b of app.querySelectorAll('[data-doc]'))b.onclick=()=>jump(b.dataset.doc,Number(b.dataset.page),b.dataset.role)
 const delimiters=[{left:'$$',right:'$$',display:true},{left:'\\[',right:'\\]',display:true},{left:'\\(',right:'\\)',display:false},{left:'$',right:'$',display:false}]
 if(window.renderMathInElement){
  for(const item of app.querySelectorAll('.math'))window.renderMathInElement(item,{delimiters,trust:false,strict:'ignore',maxExpand:500,maxSize:20,throwOnError:false})
 }
}else if(cfg.mode==='pages'){
 let n=cfg.page,scale=1.5,zoom=100,sequence=0
 const main=el('main','doc')
 const canvas=el('div','viewer')
 const side=el('aside','toc');side.hidden=true
 const hasToc=cfg.toc?.length
 if(hasToc){
  actions.append(button('目录',()=>{side.hidden=!side.hidden}))
  for(const item of cfg.toc){
   const first=item.start||item.positions?.[0]?.pages?.[0]
   const b=button(item.title||'未命名',()=>{if(innerWidth<870)side.hidden=true;paint(first)})
   b.disabled=!Number.isInteger(first)||first<1||first>cfg.pages
   side.append(b)
  }
 }
 if(cfg.questions){
  let panel=null
  actions.append(button('本卷题目',()=>{
   if(!panel){panel=catalog(true,cfg.version);main.before(panel)}
   else panel.hidden=!panel.hidden
   main.hidden=!panel.hidden
  }))
 }
 main.append(side,canvas);app.append(main)
 const control=el('div','readerbar')
 let shown=0
 currentPosition=()=>({page:shown})
 if(cfg.can_correct){
  actions.append(button('校正题页',async()=>{
   if(!shown||shown!==n||main.hidden){say('请先打开题干所在页。');return}
   const here=shown
   if(!window.confirm('将第 '+here+' 页记为这道题在当前原卷中的题干位置？仅保存本机校正，原卷和题库保持不变。'))return
   try{
    const result=await api('correct',{page:here,confirmed:true})
    cfg.message='教师已核对 · 第 '+result.first+' 页'
    say(cfg.message)
   }catch(e){say(e.message)}
  }))
 }
 const num=el('input','pageNo')
 num.type='number';num.min='1';num.max=String(cfg.pages);num.setAttribute('aria-label','页码')
 num.onchange=()=>paint(Number(num.value))
 const prev=button('上一页',()=>paint(n-1)),next=button('下一页',()=>paint(n+1))
 const ratio=button('适宽',()=>resize(100))
 control.append(prev,num,el('span','', '/ '+cfg.pages),next,button('−',()=>resize(zoom-25)),ratio,button('＋',()=>resize(zoom+25)))
 head.after(control)
 function resize(to){
  zoom=Math.max(50,Math.min(225,to));ratio.textContent=zoom===100?'适宽':zoom+'%'
  scale=zoom>150?2.5:zoom>100?2:1.5
  paint(n,false)
 }
 async function paint(page,top=true){
  if(!Number.isInteger(page)||page<1||page>cfg.pages){num.value=n;return}
  n=page;shown=0;num.value=n;prev.disabled=n===1;next.disabled=n===cfg.pages
  const id=++sequence
  const img=el('img','sheet')
  img.alt='第 '+n+' 页';img.style.width=zoom+'%'
  canvas.setAttribute('aria-busy','true')
  say('正在读取第 '+n+' 页…')
  img.onload=()=>{
   if(id!==sequence)return
   shown=n;canvas.replaceChildren(img);canvas.removeAttribute('aria-busy')
   if(top)window.scrollTo(0,0)
   say([cfg.message||'',cfg.previous?'当前展示上一份已核验副本。':'',...cfg.warnings].filter(Boolean).join('　'))
  }
  img.onerror=()=>{if(id===sequence){canvas.replaceChildren();say('此页无法显示。请检查有效期、访问权限或重新打开原件。')}}
  img.src='page?n='+n+'&scale='+scale
 }
 window.addEventListener('keydown',e=>{
  if(e.target.matches('input,button')||main.hidden)return
  if(['ArrowLeft','PageUp'].includes(e.key)){e.preventDefault();paint(n-1)}
  if(['ArrowRight','PageDown'].includes(e.key)){e.preventDefault();paint(n+1)}
 })
 paint(n)
}else if(cfg.mode==='native'){
 say('使用浏览器自带的 PDF 阅读器，请按原文档权限查看。')
 const f=el('iframe','native');f.title=cfg.title;f.src='media#page='+cfg.page
 const ref=el('a','direct','在浏览器中直接打开');ref.href=f.src;ref.target='_blank';ref.rel='noopener noreferrer'
 actions.append(ref);app.append(f)
}else if(cfg.mode==='slides'){
 const f=el('iframe','deck');f.setAttribute('sandbox','allow-scripts');f.setAttribute('allowfullscreen','')
 f.title=cfg.title;f.src='media';app.append(f)
}else if(cfg.mode==='video'){
 const v=el('video','video');v.controls=true;v.preload='metadata';v.src='media'
 currentPosition=()=>({seconds:Math.floor(v.currentTime||0)})
 v.onloadedmetadata=()=>{if(cfg.time)v.currentTime=cfg.time}
 v.onerror=()=>say('播放器无法解码此视频，可在原应用中打开。')
 app.append(v)
 for(const a of cfg.toc)app.append(button(a.time+'　'+a.title,()=>{v.currentTime=a.time.split(':').reduce((n,s)=>n*60+Number(s),0)},'origin'))
}
})()
