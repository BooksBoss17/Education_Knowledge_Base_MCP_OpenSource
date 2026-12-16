"""Readers for published teaching materials. Each iterator touches one category only."""
import hashlib
import json
import mmap
import os
import re
import sqlite3
import stat
from collections import defaultdict
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

CATEGORIES = {
    "textbooks": "TEXTBOOKS", "questions": "EXERCISE_BANK_SQLite",
    "papers": "ASSIGNMENTS_EXAMS_AND_HANDOUTS", "curriculum": "CURRICULUM_STANDARDS_AND_RESEARCH_PAPERS",
    "notes": "STUDY_NOTES_AND_KNOWLEDGE_CHECKLISTS", "lesson_plans": "LESSON_PLANS",
    "slides": "PPT", "videos": "INSTRUCTIONAL_VIDEOS",
}
IMAGE = re.compile(r'!\[[^\]]*\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+["\'][^)]*["\'])?\s*\)')
HEAD = re.compile(r"^(#{1,6})\s+(.+)")
PAGE = re.compile(r"原件第\s*(\d+)\s*页")
VISUAL = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
INDEX_DIR = "KNOWLEDGE_BASE/knowledge-search"
def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

def digest(value):
    return hashlib.sha256(value).hexdigest()

def linked(p):
    return p.is_symlink() or (p.exists() and bool(getattr(p.lstat(),"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))

def inside(root, relative):
    root = Path(root).absolute()
    relative = Path(relative)
    if linked(root) or relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise ValueError("Invalid material path")
    path = root
    for part in relative.parts:
        path = path / part
        if linked(path):
            raise ValueError("Linked material path")
    return path

def source_root(ws, scope):
    return inside(ws, Path("KNOWLEDGE_BASE") / CATEGORIES[scope])

def reader(path, *, shareable=False):
    # Only the large-WAL search pool leases handles to different threads, serially.
    conn = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=10,
                           check_same_thread=not shareable)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    return conn

def inputs(base, scope):
    if scope == "questions":
        p = inside(base, "exercises.sqlite3")
        return [p] if p.is_file() else []
    retired=set()
    if scope=="notes":
        ws=base.parent.parent
        journal=inside(ws,INDEX_DIR+"/notes.maintenance.sqlite3")
        if journal.is_file():
            with closing(reader(journal)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='retired'").fetchone():
                    obsolete={r[0] for r in db.execute("SELECT import_id FROM retired")}
                    retired.update(p for p in base.iterdir() if p.name.rpartition("__")[2] in obsolete)
        catalog=inside(ws,"tmp/checklist-import/staging.sqlite3")
        if catalog.is_file():
            with closing(reader(catalog)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='drafts'").fetchone():
                    for row in db.execute("SELECT receipt FROM drafts WHERE active=0 AND receipt IS NOT NULL"):
                        folder=json.loads(row[0]).get("folder")
                        if folder:
                            retired.add(inside(ws,folder))
    files = []
    for parent, dirs, names in os.walk(base):
        folder = Path(parent)
        dirs[:] = sorted(d for d in dirs if not linked(folder/d) and folder/d not in retired and d.lower() not in {"diagrams","images","frames"})
        for name in sorted(names):
            p = folder/name
            if (p.suffix.lower()==".md" or name=="manifest.json" or
                scope=="slides" and p.suffix.lower()==".html") and not linked(p):
                files.append(p)
    return files

def question_units(path):
    with closing(reader(path)) as db:
        refs, tags, images, generated = (defaultdict(list) for _ in range(4))
        for row in db.execute("""SELECT s.question_id,d.name,d.sha,s.number,s.section,s.role,s.anchor
                                FROM sources s JOIN documents d ON d.sha=s.doc_sha ORDER BY s.question_id,d.sha,s.anchor"""):
            refs[row[0]].append(dict(zip(row.keys()[1:],row[1:])))
        for q,tag,scope,importance in db.execute("SELECT * FROM tags ORDER BY question_id,path,scope,importance"):
            tags[q].append(dict(path=tag,scope=scope,importance=importance))
        for q,sha in db.execute("SELECT question_id,sha FROM question_images ORDER BY question_id,sha"):
            images[q].append(sha)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='generated_solution_parts'").fetchone():
            for q,role,pos in db.execute("SELECT question_id,role,position FROM generated_solution_parts ORDER BY question_id,role,position"):
                generated[q].append([role,pos])
        for row in db.execute("SELECT * FROM questions ORDER BY id"):
            q=row["id"]
            yield dict(key=q,title=f"{row['type']}题 {q}",body="\n".join(filter(None,[row["stem"],row["options"]])),
                       solution="\n".join(filter(None,[row["answer"],row["explanation"]])),
                       meta=dict(kind=row["type"],tags=tags[q],sources=refs[q],images=images[q],
                                 generated=generated[q],answer_status=row["answer_status"],file="exercises.sqlite3"))

class Slides(HTMLParser):
    def __init__(self):
        super().__init__()
        self.articles=[]
        self.active=False
        self.field=None

    def handle_starttag(self,tag,attrs):
        if tag=="article":
            self.active=True
            self.articles.append({"h2":"","pre":''})
        elif self.active and tag in ("h2","pre"):
            self.field=tag
    def handle_endtag(self,tag):
        if tag==self.field:
            self.field=None
        if tag=="article":
            self.active=False
            self.field=None
    def handle_data(self,data):
        if self.active and self.field:
            self.articles[-1][self.field]+=data

def chunks(lines, start):
    headings={}
    buf=[]
    first=start
    for n in range(start,len(lines)):
        line=lines[n]
        heading=HEAD.match(line)
        if buf and (heading or (n>first and sum(map(len,buf))>=800 and (not line.strip() or len(buf)>20))):
            yield first,n,tuple(headings.values())
            buf=[]
        if heading:
            level=len(heading[1])
            headings={k:v for k,v in headings.items() if k<level}
            headings[level]=heading[2]
        if not buf:
            first=n
        buf.append(line)
    if buf:
        yield first,len(lines),tuple(headings.values())

def keye_deck(path):
    """Read the first JSON member (deck) without materializing the inline asset map."""
    marker=b"<script type='application/json' id='classpage-data'>"
    with path.open("rb") as stream, mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as data:
        start=data.find(marker)
        if start<0:
            raise ValueError("Published Keye HTML missing deck: "+path.name)
        start+=len(marker)
        header=re.match(br'\s*\{\s*"deck"\s*:\s*',data[start:start+120])
        if not header:
            raise ValueError("Unexpected Keye export layout")
        start+=header.end()
        end=data.find(b"</script>",start)
        if end<0:
            raise ValueError("Incomplete Keye export")
        size=16384
        while True:
            block=data[start:min(start+size,end)]
            try:
                deck,_=json.JSONDecoder().raw_decode(block.decode("utf8"))
                return deck
            except (UnicodeDecodeError,json.JSONDecodeError):
                if start+size>=end:
                    raise
                size*=2

def document_units(base,p,scope,manifest):
    rel=p.relative_to(base)
    package=rel.parts[0] if len(rel.parts)>1 else p.stem
    title=manifest.get("title") or Path(str(manifest.get("source") or package)).stem
    meta={"file":rel.as_posix(),"document":title,"kind":manifest.get("kind") or scope,
          "source_sha":manifest.get("source_sha256") or manifest.get("sha256"),"package":package}
    if p.suffix.lower()==".html" and manifest.get("schema")=="keye-ppt-import-v1":
        deck=keye_deck(p)
        for ordinal,sid in enumerate(deck["order"],1):
            slide=deck["slides"][sid]
            title=slide.get("title") or f"第 {ordinal} 页"
            texts=[slide["elements"][key].get("text","") for key in slide["order"]]
            reference=slide.get("reference")
            yield dict(key=f"{rel.as_posix()}#slide{sid}",title=deck["title"]+" / "+title,
                       body="\n".join([title,*(t for t in texts if isinstance(t,str) and t.strip())]),
                       solution=slide.get("notes",""),meta={**meta,"slide":ordinal,"slide_id":sid,
                       "document":deck["title"],"revision":manifest["revision"],
                       "images":["keye:"+reference] if reference else []})
        return
    text=p.read_text(encoding="utf-8-sig")
    if p.suffix.lower()==".html":
        slides=Slides()
        slides.feed(text)
        for num,slide in enumerate(slides.articles,1):
            img=p.parent/"images"/f"{num:03}.png"
            yield dict(key=f"{rel.as_posix()}#slide{num}",title=title+" / "+slide["h2"],body=slide["pre"],solution="",
                       meta={**meta,"slide":num,"images":[img.relative_to(base).as_posix()] if img.is_file() else []})
        return
    lines=text.splitlines()
    start=0
    if lines[:1]==["---"] and "---" in lines[1:80]:
        start=lines.index("---",1)+1
        for line in lines[1:start-1]:
            k,_,v=line.partition(":")
            if k in ("source_sha256","pdf_page_start","pdf_page_end","review_status","source_filename"):
                meta[{"source_sha256":"source_sha"}.get(k,k)]=v.strip().strip('"')
    for module in manifest.get("modules",[]):
        if isinstance(module,dict) and module.get("file")==p.name:
            meta.update({k:module[k] for k in ("first_page","last_page") if k in module})
    for lo,hi,headings in chunks(lines,start):
        raw="\n".join(lines[lo:hi]).strip()
        if not raw or all(not line.strip() or HEAD.match(line) for line in lines[lo:hi]):
            continue
        images=[]
        for link in IMAGE.finditer(raw):
            target=rel.parent/unquote(link[1] or link[2])
            if target.suffix.lower() in VISUAL and not target.is_absolute() and not target.drive and ".." not in target.parts:
                images.append(target.as_posix())
        page=next((m[1] for h in reversed(headings) if (m:=PAGE.search(h))),None)
        yield dict(key=f"{rel.as_posix()}#L{lo+1}",title=" / ".join([title,*headings]),body=raw,solution="",
                   meta={**meta,"line_start":lo+1,"line_end":hi,"page":page,"images":list(dict.fromkeys(images))})

def units(base,scope,files):
    if scope=="questions":
        if files:
            yield from question_units(files[0])
        return
    manifests={p.parent:json.loads(p.read_text(encoding="utf-8-sig")) for p in files if p.name=="manifest.json"}
    for p in files:
        if p.name!="manifest.json":
            yield from document_units(base,p,scope,manifests.get(p.parent,{ }))
