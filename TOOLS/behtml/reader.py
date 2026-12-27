"""Loopback-only reader. Tokens live in memory for the lifetime of a host."""
from __future__ import annotations
from collections import OrderedDict
from functools import lru_cache
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import base64,gzip,hashlib,html,json,mimetypes,os,re,secrets,threading,time
from .foundation import (Problem, data, dump, epoch, file_sha, get_one, inside, local, metadata, need,
                         problem, root, short, token, ensure, reg_file)
from . import jobs,questions,references
from .catalog import Catalog,details,FOLDERS

STATIC=Path(__file__).with_name('static')
h=html.escape
@lru_cache(maxsize=12)
def resource(name):
    if name in ('katex.min.css','katex.min.js','auto-render.min.js'):
        return gzip.decompress((STATIC/'katex'/(name+'.gz')).read_bytes())
    return (STATIC/name).read_bytes()

def safe_json(obj):
    return dump(obj).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')

def shell(title,body,config,math=False,offline=False):
    def script(name):
        if not offline:return '<script src="'+name+'"></script>'
        return '<script>'+resource(name).decode().replace('</script','<\\/script')+'</script>'
    def style(name):
        if not offline:return '<link rel="stylesheet" href="'+name+'">'
        return '<style>'+resource(name).decode()+'</style>'
    head='<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    if offline:head+='''<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; base-uri 'none'">'''
    return (head+'<title>'+h(title)+'</title>'+style('reader.css')+(style('katex.min.css')if math else '')+
        '</head><body><div id="app">'+body+'</div><script type="application/json" id="settings">'+safe_json(config)+'</script>'+
        (script('katex.min.js')+script('auto-render.min.js')if math else '')+script('reader.js')+'</body></html>').encode()

def attachments(item,info):
    """Show an explicitly verified off-page illustration in a separate teacher pane."""
    supp=info.get('supplement')or []
    if not supp:return ''
    import zipfile,io
    from PIL import Image
    need(item.fmt=='docx' and item.kind!='temporary' and len(supp)<=4 and
         file_sha(item.source)==item.sha,'原件附图无法核对')
    parts=[]
    with zipfile.ZipFile(item.source)as package:
        names=package.namelist()
        for member in supp:
            name=member['member']
            need(re.fullmatch(r'word/media/[\w.-]{1,100}\.(?:png|jpe?g)',name,re.I)
                 and names.count(name)==1,'未核准的附图')
            rec=package.getinfo(name)
            need(rec.file_size<=4*1024**2,'附图过大')
            payload=package.read(rec)
            need(hashlib.sha256(payload).hexdigest()==member['sha256'],'附图已有变化')
            with Image.open(io.BytesIO(payload))as im:
                need(im.format in ('PNG','JPEG')and im.width*im.height<=12000000,'附图尺寸异常')
                mime=Image.MIME[im.format]
                im.verify()
            encoded=base64.b64encode(payload).decode('ascii')
            parts.append('<img alt="原件附图" src="data:'+mime+';base64,'+encoded+'">')
    return ('<details class="attachment"><summary>查看原稿纸张范围外的附图</summary>'
        '<p>此图存于原件内，位置在纸张边界以外，单独列出以便核对。</p>'+''.join(parts)+'</details>')

def card_content(q,offline=False,preferred=None):
    title='题目 '+q['question_id']
    generated={p['role'] for p in q.get('generated',[])}
    result=['<article class="card"><div class="kicker">'+h(q['kind'])+'　·　'+h(q['question_id'])+'</div>']
    for part,body in q['parts'].items():
        solution=part in ('answer','explanation')
        if solution:
            result.append('<details><summary>'+questions.LABELS[part]+('　<span class="flag">含补写内容</span>' if part in generated else '')+'</summary>')
        result.append('<div class="math">'+questions.render_text(body,q['_images'])+'</div>')
        if solution:result.append('</details>')
    if q['view']=='teacher':
        for t in q['tags']:result.append('<div class="tag">'+h(str(t['path']))+'</div>')
        groups={}
        for src in q['sources']:
            key=(src['version_id'],src['number'],src['role'])
            groups.setdefault(key,[]).append(src)
        result.append('<h3>出处</h3>')
        for (version,num,role),spans in sorted(groups.items(),key=lambda v:(v[0][0]!=preferred,questions.ROLES.index(v[0][2]),v[0][1])):
            label=questions.LABELS[role]+' · '+spans[0]['title']+' · 第 '+num+' 题'
            if preferred==version:label='本卷 · '+label
            page=0
            if all('first'in s for s in spans):
                page=min(s['first'] for s in spans);end=max(s['last'] for s in spans)
                label+=' · 候选第 '+str(page)+('–'+str(end)if page!=end else '')+' 页'
            if not page and role=='stem':label+=' · 查找来源页'
            label+=' · '+', '.join(s['anchor']for s in spans)
            if offline:result.append('<p class="origin">'+h(label)+'</p>')
            else:result.append('<button class="origin" data-doc="'+h(version)+'" data-role="'+h(role)+'" data-page="'+str(page or 1)+'">'+h(label)+' ↗</button>')
    return title,''.join(result)+'</article>'

def download(ws,item,question_id,view,fmt,catalog):
    """Export only an explicitly requested, independently portable file."""
    need(fmt in ('html','pdf'),'导出格式为 html 或 pdf')
    if question_id:
        need(fmt=='html','题卡请导出为网页')
        q=questions.card(catalog,question_id,view,True)
        title,body=card_content(q,True)
        content=shell(title,body,dict(mode='card',offline=True,title=title),True,True)
    else:
        need(item and view=='teacher' and item.fmt in jobs.FORMATS,"此入口支持文档或题卡导出")
        source,info=jobs.ready_file(ws,item)
        need(info.get('engine')!='native-pdf','兼容阅读模式只允许在原生 PDF 阅读器内按原权限打开。')
        need(not info.get('previous'),'暂时只有旧版，请等当前预览就绪后再导出')
        title=item.name
        if fmt=='pdf':
            need(source.stat().st_size<=256*1024**2,'文件过大，请直接使用原件')
            content=source.read_bytes()
            need(hashlib.sha256(content).hexdigest()==info['sha256'],'导出期间成品发生改变')
        else:
            from .rendering import pdf_page
            need(1<=info['pages']<=32,"超过 32 页的文稿请导出 PDF")
            chunks=[];total=0;stamp=reg_file(source)
            for n in range(1,info['pages']+1):
                raw=pdf_page(source,n,scale=1.5)
                total+=len(raw)
                need(total<=56*1024**2,"离线网页超过体积限制，请导出 PDF")
                chunks.append('<img class="sheet" alt="第 '+str(n)+' 页" src="data:image/png;base64,'+base64.b64encode(raw).decode()+'">')
            need(reg_file(source)==stamp,"导出期间源文件已改变")
            content=shell(title,attachments(item,info)+'<main class="pages">'+''.join(chunks)+'</main>',dict(mode='export',offline=True,title=title),offline=True)
    out=ensure(ws,'Output','BeHTML')
    suffix='.'+fmt
    file=inside(out,'预览-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(4)+suffix)
    with file.open('xb')as f:f.write(content)
    digest=hashlib.sha256(content).hexdigest()
    need(file_sha(file)==digest,'导出回读失败')
    report=dict(file=file.relative_to(ws).as_posix(),format=fmt,bytes=len(content),sha256=digest,view=view)
    if not question_id:
        report['warnings']=list(info.get('warnings',[]))
        if fmt=='pdf'and info.get('supplement'):
            report['warnings'].append('独立 PDF 仅保留纸内版面，纸外附图请用离线网页。')
    return report

def slide_start(path,item,page):
    """Set the documented zero-based play option in the served copy only.

    The embedded player has its own opaque sandbox. No parent DOM access,
    postMessage bridge, mutable source HTML or arbitrary script parameters.
    """
    need(type(page)is int and 1<=page<=len(item.meta['pages']),'课件页码无效')
    if page==1:return None
    slide=item.meta['pages'][page-1]['id']
    need(isinstance(slide,str)and re.fullmatch('[a-zA-Z0-9._-]{1,192}',slide),'当前页标识不受支持')
    size=reg_file(path)[2];start=max(0,size-128*1024)
    with path.open('rb')as raw:
        raw.seek(start)
        tail=raw.read(128*1024)
    hook=b'dispose = play(pack.deck, id=>pack.assets[id],stage,controls,{'
    function=tail.rfind(b'function playOffline() {')
    need(function>=0 and b'opts.page || 0'in tail[:function] and tail[function:].count(hook)==1,
         '这份课件的播放器不支持指定起始页，请从首页打开。')
    position=tail.index(hook,function)
    need(b'Classpage.playOffline();'in tail[position:],'课件放映入口不完整')
    # Only an allowlisted manifest identifier and a checked integer enter this code.
    index=str(page-1)
    init=('if(pack.deck.order['+index+']!=='+safe_json(slide)+'){stage.textContent="课件页序已更新，请重新选择。";return;}'
          'stage.dataset.behtmlStart="'+str(page)+'";').encode()
    return start+position,len(hook),init+hook+b'page:'+index.encode()+b','

class Http(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False
    request_queue_size=12
    def get_request(self):
        sock,addr=super().get_request();sock.settimeout(15);return sock,addr
    def handle_error(self,*args):pass

class Reader:
    def __init__(self,ws,*,input_roots=()):
        self.input_roots=tuple(input_roots)
        self.ws=root(ws)
        self.grants=OrderedDict();self.lock=threading.RLock()
        self.http=None;self.draw=threading.BoundedSemaphore(2)
        self.pages=OrderedDict();self.size=0
    def start(self):
        with self.lock:
            if not self.http:
                http=Http(('127.0.0.1',0),Request)
                http.reader=self
                self.addr='127.0.0.1:'+str(http.server_port)
                self.http=http
                threading.Thread(target=http.serve_forever,daemon=True,name='behtml-reader').start()
    def close(self):
        with self.lock:
            self.grants.clear();self.pages.clear();self.size=0
            http=self.http;self.http=None
        if http:
            http.shutdown();http.server_close()
    def issue(self,ticket):
        self.start();now=epoch()
        with self.lock:
            for key in list(self.grants):
                if self.grants[key]['expires']<=now:self.grants.pop(key,None)
            while len(self.grants)>=96:self.grants.popitem(last=False)
            key=secrets.token_urlsafe(30)
            ticket.setdefault('expires',now+1800)
            self.grants[key]=ticket
        return dict(url='http://'+self.addr+'/'+key+'/',expires=ticket['expires'],view=ticket['view'],
                    mode=ticket['mode'],lifetime='仅在本机当前 MCP 会话存续期间可用')
    def library(self,view='teacher'):
        need(view in ('teacher','stem'),'阅读视图无效')
        return self.issue(dict(mode='library',view=view))
    def card(self,qid,view,preferred=None):
        qid=questions.normalize(qid)
        doc=questions.card(Catalog(self.ws),qid,view)
        if preferred:
            need(view=='teacher' and any(x['version_id']==preferred and x['role']=='stem'for x in doc['sources']),
                 '当前试卷没有这一题干')
        return self.issue(dict(mode='card',qid=qid,view=doc['view'],preferred=preferred))
    def document(self,item,page=1,seconds=0,message="",correction=None):
        file,info=jobs.ready_file(self.ws,item)
        mode='native'if info.get('engine')=='native-pdf'else'video'if item.kind=='videos'else'slides'if item.kind=='slides'else'pages'
        need(type(page)is int and 1<=page<=info.get('pages',1),'页码超出范围')
        need(type(seconds)in (int,float) and 0<=seconds<=info.get('duration',0),'时间超出范围')
        ticket=dict(mode=mode,view='teacher',item=item,path=file,info=info,stamp=reg_file(file),
            message=message,correction=correction,source_stamp=reg_file(item.source),proof_stamp=reg_file(item.proof),page=page,seconds=seconds)
        if mode=='slides':ticket['slide_start']=slide_start(file,item,page)
        if item.kind=='temporary':ticket['expires']=item.extra['expires']
        return dict(**self.issue(ticket),pages=info.get('pages'),warnings=info.get('warnings',[]),
                    previous=bool(info.get('previous')),name=item.name)
    def check(self,t):
        need(t['expires']>epoch(),'阅读入口已过期')
        if 'item'not in t:return
        item=t['item']
        need(reg_file(local(self.ws,t['path']))==t['stamp'] and reg_file(local(self.ws,item.proof))==t['proof_stamp']
            and reg_file(local(self.ws,item.source))==t['source_stamp'],'资料已更新，请重新打开')
        with metadata(self.ws)as db:
            r=get_one(db,'SELECT revision,hidden FROM presentations WHERE material=?',item.material)
            need((r is None or not r['hidden'] and r['revision']==item.revision) and
                not get_one(db,'SELECT 1 FROM current_editions WHERE old_material=?',item.material),'阅读授权已变更')
            if 'generation'in t['info']:
                row=get_one(db,'SELECT result FROM plans WHERE key=?',jobs.key_for(self.ws,item))
                need(row and row['result'] and json.loads(row['result'])['generation']==t['info']['generation'],'版式已更新')
        if item.kind=='notes':
            from .catalog import active_notes
            inactive,active=active_notes(self.ws)
            need(item.meta['id']not in inactive,"当前专题已撤旧")
    def draw_page(self,t,n,scale):
        need(1<=n<=t['info']['pages'] and scale in (1,1.5,2,2.5),'参数不正确')
        key=(t['stamp'],n,scale)
        with self.lock:
            if key in self.pages:
                self.pages.move_to_end(key);return self.pages[key]
        from .rendering import pdf_page
        with self.draw:
            self.check(t)
            raw=pdf_page(t['path'],n,scale=scale)
            self.check(t)
        with self.lock:
            if key not in self.pages:
                self.pages[key]=raw;self.size+=len(raw)
            while self.size>64*1024**2 or len(self.pages)>24:
                self.size-=len(self.pages.popitem(last=False)[1])
        return raw

def entry(ws,t):
    if t['mode']=='card':
        card=questions.card(Catalog(ws),t['qid'],t['view'],True)
        title,body=card_content(card,preferred=t.get('preferred'))
        return shell(title,body,dict(title=title,mode='card',view=t['view'],can_cite=t['view']=='teacher'),True)
    if t['mode']=='library':
        return shell("教育知识库",'',dict(title="教育知识库",mode="library",view=t['view']))
    item=t['item']
    cfg=dict(mode=t['mode'],view=t['view'],title=item.name,page=t['page'],time=t['seconds'],
         can_cite=item.kind!='temporary' and not t['info'].get('previous'),can_correct=bool(t.get('correction')),
         message=t.get('message'),pages=t['info'].get('pages'),previous=t['info'].get('previous'),warnings=t['info'].get('warnings',[]),
         toc=details(item,0,200)['items'],questions=item.extra.get('question_source',False),version=item.version)
    return shell(item.name,attachments(item,t['info']),cfg)

class Request(BaseHTTPRequestHandler):
    server_version='BeHTML'
    sys_version=''
    def log_message(self,*args):pass
    def headers_for(self,status,kind,size,more=None,deck=False):
        self.send_response(status)
        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'SAMEORIGIN',
          'Cross-Origin-Resource-Policy':'same-origin','Permissions-Policy':'camera=(), microphone=(), geolocation=()',
          'Referrer-Policy':'no-referrer','Content-Type':kind,'Content-Length':str(size)}
        headers['Content-Security-Policy']=(
          "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; font-src data: blob:; media-src data: blob:; worker-src blob:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'" if deck else
          "default-src 'none'; img-src 'self' data:; font-src data:; media-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
        headers.update(more or {})
        for key,v in headers.items():self.send_header(key,str(v))
        self.end_headers();self.sent=True
    def send_bytes(self,content,kind='application/json; charset=utf-8',status=200):
        self.headers_for(status,kind,len(content))
        if self.command!='HEAD':self.wfile.write(content)
    def reply(self,obj):self.send_bytes(dump(obj).encode())
    def file(self,t):
        video=t['mode']=='video';native=t['mode']=='native';path=t['path']
        kind='application/pdf'if native else mimetypes.guess_type(str(path))[0] if video else 'text/html; charset=utf-8'
        need(not video or kind and kind.startswith('video/'),'不支持的媒体')
        size=t['stamp'][2];lo=0;hi=size-1;status=200;extra={}
        if native:extra['Content-Disposition']='inline; filename="original.pdf"'
        if video or native:
            extra['Accept-Ranges']='bytes'
            raw=self.headers.get('Range')
            if raw:
                m=re.fullmatch(r'bytes=(\d*)-(\d*)',raw)
                if m and (m[1]or m[2]):
                    if m[1]:
                        lo=int(m[1]);hi=min(hi,int(m[2])) if m[2] else hi
                    else:lo=max(0,size-int(m[2]))
                else:lo=size
                if not 0<=lo<=hi:
                    self.headers_for(416,kind,0,{'Content-Range':'bytes */'+str(size)});return
                extra['Content-Range']=f'bytes {lo}-{hi}/{size}';status=206
        with path.open('rb')as f:
            need(reg_file(path)==t['stamp'],'文件已变更')
            change=t.get('slide_start')
            length=hi-lo+1+(len(change[2])-change[1] if change else 0)
            self.headers_for(status,kind,length,extra,not (video or native))
            if self.command=='HEAD':return
            f.seek(lo)
            while lo<=hi:
                if change and lo==change[0]:
                    self.wfile.write(change[2])
                    lo+=change[1]
                    f.seek(lo);change=None
                    continue
                count=min(hi-lo+1,256*1024)
                if change:count=min(count,change[0]-lo)
                b=f.read(count)
                if not b:break
                self.wfile.write(b);lo+=len(b)
    def route(self):
        reader=self.server.reader
        if self.headers.get('Host')!=reader.addr:return self.send_bytes(b'','text/plain',404)
        uri=urlsplit(self.path)
        match=re.fullmatch('/([A-Za-z0-9_-]{40})/([a-z0-9._-]*)',uri.path)
        need(match and not uri.scheme and not uri.netloc,'入口不存在')
        with reader.lock:t=reader.grants.get(match[1])
        need(t is not None,'阅读入口失效')
        reader.check(t);res=match[2];ws=reader.ws
        if self.command=='POST':
            need(res=='access' and self.headers.get('Origin')=='http://'+reader.addr and self.headers.get('X-Reading')=='1',
                 '只允许当前阅读器操作')
            count=int(self.headers.get('Content-Length','0'))
            need(0<count<4096,'请求长度错误')
            return self.access(t,json.loads(self.rfile.read(count)))
        if not res:return self.send_bytes(entry(ws,t),'text/html; charset=utf-8')
        if res in ('reader.js','reader.css','katex.min.css','katex.min.js','auto-render.min.js'):
            return self.send_bytes(resource(res),'text/css' if res.endswith('css')else'text/javascript')
        if t['mode']=='pages'and res=='page':
            query=parse_qs(uri.query)
            return self.send_bytes(reader.draw_page(t,int(query['n'][0]),float(query.get('scale',['1.5'])[0])),'image/png')
        if t['mode']in ('slides','video','native')and res=='media':return self.file(t)
        raise Problem("无权请求该资源")
    def access(self,t,args):
        reader=self.server.reader;ws=reader.ws
        action=args.get('action');mode=t['mode'];view=t['view']
        teacher=view=='teacher';q=args.get('query','');offset=args.get('offset',0)
        c=Catalog(ws)
        if not teacher:need(mode=='library' and action in ('questions','card'),'题面阅读仅可访问题面')
        if action=='cite'and teacher:
            if mode=='card':
                return self.reply(dict(reference=references.question_ref(c,t['qid'])))
            need('item'in t,'请先选择一份资料')
            item=c.find(t['item'].version)
            point={}
            if mode=='pages':point['page']=args.get('page')
            if mode=='video':point['seconds']=args.get('seconds')
            if point:need(None not in point.values(),'请等待资料就绪')
            return self.reply(dict(reference=references.doc_ref(ws,item,t['info'],**point)))
        if action=='correct'and teacher and mode=='pages':
            from .api import locate
            ctx=t.get('correction')
            need(ctx and args.get('confirmed')is True and not t['info'].get('previous'),'请从题干出处核对页码')
            response=locate(ws,c,dict(**ctx,action='set_page',first=args.get('page'),confirmed=True),view)
            with reader.lock:t['correction']={**ctx,'revision':response['revision']}
            return self.reply({'first':response['first']})
        if action=='list' and mode=='library':
            result=c.list(cat=args.get('category')or None,query=q,offset=offset,limit=24)
            with metadata(ws)as db:
                for row in result['rows']:
                    st=get_one(db,'SELECT p.state FROM plans p JOIN links l ON l.preview_key=p.key WHERE l.version=?',row['version_id'])
                    row['state']=st[0] if st else 'available' if row['format']not in ('doc','docx')else 'absent'
            return self.reply(result)
        if action in ('questions','card'):
            vid=args.get('version')
            need(mode=='library' or mode=='pages'and vid==t['item'].version and t['item'].extra.get('question_source'),'题库入口不可用')
            if action=='questions':
                return self.reply(questions.browse(c,offset=offset,limit=20,query=q,view=view,version_id=vid or '',
                    tag=args.get('tag',''),kind=args.get('kind','')))
            if mode=='pages':
                question=questions.card(c,args['question'],view)
                need(any(s['version_id']==vid for s in question.get('sources',[])),'该题不属于此卷')
            return self.reply(reader.card(args['question'],view,vid if mode=='pages'else None))
        need(action in ('open','prepare')and mode in ('library','card')and teacher,'当前凭证不能访问此入口')
        item=c.find(args.get('version'))
        if mode=='card':
            related=questions.card(c,t['qid'],'teacher')['sources']
            need(any(s['version_id']==item.version for s in related),'非当前题目出处')
        if item.fmt in ('doc','docx'):
            state=jobs.status(ws,item)
            if state['state']!='ready':
                if action=='prepare':
                    extra=args.get('large') is True and state.get('problem')in ('office','worker','timeout','limit')
                    state=jobs.enqueue(ws,[item],large_document=extra,input_roots=reader.input_roots)['entries'][0]
                return self.reply(state)
        page=args.get('page',1)
        message='';correction=None
        if mode=='card' and args.get('role')=='stem':
            from .api import locate
            point=locate(ws,c,dict(version_id=item.version,question_id=t['qid']),view)
            if point.get('binding'):
                correction={k:point[k]for k in ('question_id','version_id','binding','revision')}
            if point.get('first'):
                page=point['first']
                prefix='教师已核对 · 第 ' if point['precision']=='teacher_page' else '候选位置 · 第 '
                message=prefix+str(page)+(' 至 '+str(point['last']) if page!=point['last']else '')+' 页，请核对题号。'
            else:
                page=1;message='未能确认唯一页码，已为你打开对应原卷。'
        return self.reply(reader.document(item,page=page,message=message,correction=correction))
    def do_GET(self):
        self.sent=False
        try:self.route()
        except (ConnectionError,TimeoutError):pass
        except Exception as exc:
            if not self.sent:
                try:self.send_bytes(dump({'error':problem(exc)}).encode(),status=403)
                except OSError:pass
    do_POST=do_HEAD=do_GET
