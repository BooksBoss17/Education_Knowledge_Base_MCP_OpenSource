"""Common local-only file checks. No model dependencies or initialization on import."""
from __future__ import annotations
from pathlib import Path
from contextlib import contextmanager
import hashlib, json, os, re, sqlite3, stat, time, uuid, threading
from collections import OrderedDict

class Problem(ValueError):
    pass

def need(cond, message):
    if not cond:
        raise Problem(message)

def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)

def token(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()

def root(path):
    p = Path(path)
    need(p.is_absolute() and ".." not in p.parts, "需要已授权的绝对目录")
    need(not str(p).startswith(("\\\\","//")) and p.is_dir(), "仅支持本地目录")
    for part in reversed([p, *p.parents]):
        need(not indirect(part.lstat()), "不读取目录联接或符号链接")
    return p.resolve(strict=True)

def indirect(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st,"st_file_attributes",0)&1024)

def safe_name(name):
    return (isinstance(name,str) and 0 < len(name) <=255 and name not in ('.','..')
            and name==name.rstrip(" .") and not re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            and not re.match(r"(?i)^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?$",name))

def inside(base, *relative):
    result=Path(base)
    for rel in relative:
        s=str(rel).replace("\\","/")
        need(s and not s.startswith("/") and ":" not in s, "非法相对路径")
        for part in s.split("/"):
            need(safe_name(part), "非法相对路径分量")
            result=result/part
            try:
                info=result.lstat()
            except FileNotFoundError:
                continue
            need(not indirect(info),"拒绝间接路径")
            if not stat.S_ISDIR(info.st_mode):
                need(stat.S_ISREG(info.st_mode) and info.st_nlink==1, "只读取普通单链接文件")
    return result

def local(base, candidate):
    file=Path(candidate)
    if file.is_absolute():
        need(file.is_relative_to(base),"路径不在授权根目录")
        file=file.relative_to(base)
    return inside(base,file)

def permitted(roots,candidate):
    p=Path(candidate)
    if not p.is_absolute():
        p=Path(roots[0])/p
    for r in roots:
        if p.is_relative_to(r):
            found=local(root(r),p)
            need(found.is_file(),"请选择普通文件")
            return found
    raise Problem("输入不在已配置根内")

def ensure(base,*rel):
    p=inside(base,*rel)
    p.mkdir(parents=True,exist_ok=True)
    return inside(base,*rel)

def reg_file(p):
    info=p.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and not indirect(info),"资料文件异常")
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)

def file_sha(p):
    before=reg_file(p)
    with p.open('rb')as f:
        val=hashlib.file_digest(f,'sha256').hexdigest()
    need(reg_file(p)==before,"文件在核对期间改变")
    return val

def valid_sha(s):
    return isinstance(s,str) and re.fullmatch('[a-f0-9]{64}',s) is not None

def data(p, cap=32*1024**2):
    need(reg_file(p)[2] <= cap, "清单过大，请单独核对")
    with p.open('r',encoding='utf-8-sig')as f:
        return json.load(f)

def atomic(p, payload):
    draft=p.with_name('.'+uuid.uuid4().hex+'.tmp')
    try:
        with draft.open('xb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(draft,p)
    finally:
        draft.unlink(missing_ok=True)

def short(s,limit=128):
    need(isinstance(s,str) and 0<len(s.strip())<=limit and not re.search(r"[\x00-\x1f]",s),"名称为空、过长或含控制字符")
    return s.strip()

def check_db(path):
    for tail in ("","-shm","-wal","-journal"):
        inside(path.parent,path.name+tail)

@contextmanager
def readonly(path):
    check_db(path)
    need(path.is_file(),"资料库不可用")
    # Immutable avoids creating wal/shm files when the publisher is idle.
    live=any(Path(str(path)+tail).exists() for tail in ("-wal","-journal"))
    stamp=reg_file(path)
    db=sqlite3.connect(path.as_uri()+"?mode=ro"+("" if live else "&immutable=1"),uri=True,timeout=4)
    try:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA temp_store=MEMORY')
        db.execute('BEGIN')
        yield db
        if not live:
            need(stamp==reg_file(path) and not any(Path(str(path)+x).exists()for x in ('-wal','-journal')), "数据库已变化，请刷新")
    finally:
        db.close()

SCHEMA = """
CREATE TABLE IF NOT EXISTS presentations(
    material TEXT PRIMARY KEY, name TEXT, folder TEXT, hidden INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS plans(
    key TEXT PRIMARY KEY, source_sha TEXT NOT NULL, format TEXT NOT NULL,
    state TEXT NOT NULL, manager_job TEXT, attempt INTEGER NOT NULL, updated INTEGER NOT NULL,
    result TEXT, problem TEXT, profile TEXT NOT NULL, generation TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS links(
    version TEXT PRIMARY KEY, material TEXT NOT NULL, preview_key TEXT, source_sha TEXT NOT NULL,
    route TEXT, updated INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS links_material ON links(material);
CREATE TABLE IF NOT EXISTS legacy(
    scope TEXT NOT NULL, source_sha TEXT NOT NULL, manifest_sha TEXT NOT NULL, PRIMARY KEY(scope,source_sha));
CREATE TABLE IF NOT EXISTS temp_sessions(
    ident TEXT PRIMARY KEY,version TEXT UNIQUE NOT NULL,proof_sha TEXT NOT NULL,expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS page_corrections(
    qid TEXT NOT NULL,version TEXT NOT NULL,binding TEXT NOT NULL,first_page INTEGER,last_page INTEGER,
    revision INTEGER NOT NULL,updated INTEGER NOT NULL,PRIMARY KEY(qid,version));
CREATE TABLE IF NOT EXISTS receipt_events(
    event_id TEXT PRIMARY KEY, scope TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS recordings(
    lesson TEXT PRIMARY KEY, evidence TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS current_editions(
    old_material TEXT PRIMARY KEY,new_material TEXT UNIQUE NOT NULL,updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS changes(
    seq INTEGER PRIMARY KEY, material TEXT NOT NULL, action TEXT NOT NULL, details TEXT NOT NULL, stamp INTEGER NOT NULL);
"""
def metapath(ws):
    return inside(ws,'.education-mcp','library-v1','catalog.sqlite3')

@contextmanager
def metadata(ws, write=False):
    p=metapath(ws)
    if not write:
        if not p.exists():
            yield None
        else:
            check_db(p)
            db=sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=10)
            try:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA query_only=ON")
                db.row_factory=sqlite3.Row
                db.execute("BEGIN")
                yield db
            finally:
                db.close()
        return
    ensure(ws,'.education-mcp','library-v1')
    check_db(p)
    db=sqlite3.connect(p,timeout=15)
    try:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript(SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    finally:
        db.close()

def epoch():
    return int(time.time())

def get_one(db,query,*args):
    return db.execute(query,args).fetchone() if db is not None else None

def validate_code(s,prefix):
    need(isinstance(s,str) and re.fullmatch(prefix+'[0-9a-f]{32}',s), "标识无效")
    return s

def scope_id(ws):
    return token([os.path.normcase(str(ws))])[:24]

def problem(exc):
    if isinstance(exc,Problem):return str(exc)
    if isinstance(exc,(FileNotFoundError,NotADirectoryError)):return "找不到有效的来源或成品"
    if isinstance(exc,(PermissionError,sqlite3.OperationalError)):return "文件被占用或无权读取，请稍后重试"
    return "无法处理该项，请核对来源、文件结构、权限和版本"
