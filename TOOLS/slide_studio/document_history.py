"""Saved document checkpoints. Snapshot bodies and assets stay in the existing version store."""
import time
from deck import Conflict, check

SCHEMA = """
CREATE TABLE IF NOT EXISTS document_saves(
 deck TEXT PRIMARY KEY, revision INTEGER NOT NULL, saved_ms INTEGER NOT NULL DEFAULT 0,
 keep_count INTEGER NOT NULL DEFAULT 4, idle_hours REAL NOT NULL DEFAULT 6);
CREATE TABLE IF NOT EXISTS library_retention(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 keep_count INTEGER NOT NULL CHECK(keep_count BETWEEN 1 AND 100),
 idle_hours REAL NOT NULL CHECK(idle_hours BETWEEN 0.01 AND 8760));
-- Prefer the most recently opened customized document on a legacy library's first upgrade.
INSERT OR IGNORE INTO library_retention
 SELECT 1,coalesce(old.keep_count,4),coalesce(old.idle_hours,6)
 FROM (SELECT 1) LEFT JOIN document_saves old ON old.deck=(
   SELECT s.deck FROM document_saves s JOIN decks d ON d.id=s.deck
   LEFT JOIN opened_decks o ON o.deck=s.deck
   WHERE s.keep_count!=4 OR s.idle_hours!=6
   ORDER BY o.seq DESC,s.saved_ms DESC,s.rowid DESC LIMIT 1)
 WHERE NOT EXISTS (SELECT 1 FROM library_retention);
CREATE TABLE IF NOT EXISTS document_checkpoints(
 deck TEXT NOT NULL, revision INTEGER NOT NULL, saved_ms INTEGER NOT NULL, major INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(deck,revision));
CREATE TABLE IF NOT EXISTS document_event_ids(seq INTEGER PRIMARY KEY,deck TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS forget_document_event AFTER DELETE ON file_changes BEGIN
 DELETE FROM document_event_ids WHERE seq=OLD.seq;
END;
CREATE TRIGGER IF NOT EXISTS delete_document_checkpoints AFTER DELETE ON decks BEGIN
 DELETE FROM document_saves WHERE deck=OLD.id;
 DELETE FROM document_checkpoints WHERE deck=OLD.id;
END;
"""

def now_ms():
    return time.time_ns() // 1_000_000

def baseline(db,key,revision):
    sync=db.execute("SELECT revision FROM working_file_sync WHERE deck=?", (key,)).fetchone()
    base=sync[0] if sync and sync[0]>=0 else revision
    db.execute("INSERT OR IGNORE INTO document_saves(deck,revision) VALUES(?,?)",(key,base))

def same(db,key,a,b):
    if a==b:
        return True
    return bool(db.execute("""SELECT a.body=b.body FROM versions a JOIN versions b ON b.deck=a.deck
        WHERE a.deck=? AND a.revision=? AND b.revision=?""",(key,a,b)).fetchone()[0])

def archive(db,row,major=False):
    if not row["saved_ms"]:
        return
    changed=db.execute("""INSERT INTO document_checkpoints VALUES(?,?,?,?) ON CONFLICT(deck,revision)
        DO UPDATE SET major=1 WHERE excluded.major=1 AND major=0""",(row["deck"],row["revision"],row["saved_ms"],int(major)))
    if changed.rowcount:
        if major:
            db.execute("DELETE FROM document_checkpoints WHERE deck=? AND revision<? AND major=0",
                       (row["deck"],row["revision"]))
        trim(db,row["deck"],row["keep_count"])

def trim(db,key,count):
    db.execute("""DELETE FROM document_checkpoints WHERE deck=? AND revision IN
      (SELECT revision FROM document_checkpoints WHERE deck=? AND major=0 AND revision>
       (SELECT coalesce(max(revision),-1) FROM document_checkpoints WHERE deck=? AND major=1)
       ORDER BY revision DESC LIMIT -1 OFFSET ?)""",(key,key,key,count))

def retention(db, changes=None):
    current=dict(db.execute("SELECT keep_count AS count,idle_hours AS hours FROM library_retention WHERE singleton=1").fetchone())
    if changes is None:
        return current
    count,hours=changes.get("count"),changes.get("hours")
    check(type(count) is int and 1<=count<=100 and type(hours) in (int,float) and 0.01<=hours<=8760,
          "普通版本数范围为 1–100，静置时长范围为 0.01–8760 小时")
    if "expected" in changes and changes["expected"]!=current:
        raise Conflict("其他窗口已更新版本规则，请重新打开设置后再应用")
    db.execute("UPDATE library_retention SET keep_count=?,idle_hours=? WHERE singleton=1",(count,hours))
    return {"count":count,"hours":hours}

def library_settings(store, changes=None):
    with store.db() as db:
        if changes is not None:
            db.execute("BEGIN IMMEDIATE")
        return retention(db,changes)

def policy(db,key):
    row=db.execute("SELECT * FROM document_saves WHERE deck=?",(key,)).fetchone()
    check(row,"请先打开这份幻灯片")
    rules=retention(db)
    changed=(row["keep_count"],row["idle_hours"])!=(rules["count"],rules["hours"])
    if changed:
        db.execute("UPDATE document_saves SET keep_count=?,idle_hours=? WHERE deck=?",(rules["count"],rules["hours"],key))
        row=db.execute("SELECT * FROM document_saves WHERE deck=?",(key,)).fetchone()
    if row["saved_ms"] and now_ms()-row["saved_ms"]>=row["idle_hours"]*3600000:
        archive(db,row,True)
    if changed:
        trim(db,key,rules["count"])
    return row

def saved(db,key,revision,*,explicit=True):
    row=db.execute("SELECT * FROM document_saves WHERE deck=?",(key,)).fetchone()
    if row is None:
        db.execute("INSERT INTO document_saves(deck,revision,saved_ms) VALUES(?,?,?)",(key,revision,now_ms()))
        return
    policy(db,key)
    if not same(db,key,row["revision"],revision):
        db.execute("UPDATE document_saves SET revision=?,saved_ms=? WHERE deck=?",(revision,now_ms(),key))
    elif explicit:
        pinned=db.execute("SELECT major FROM document_checkpoints WHERE deck=? AND revision=?",
                          (key,row["revision"])).fetchone()
        if not pinned or not pinned[0]:
            stamp=now_ms()
            db.execute("UPDATE document_saves SET saved_ms=? WHERE deck=?",(stamp,key))
            db.execute("UPDATE document_checkpoints SET saved_ms=? WHERE deck=? AND revision=?",
                       (stamp,key,row["revision"]))

def status(db,key,revision):
    row=db.execute("SELECT revision FROM document_saves WHERE deck=?",(key,)).fetchone()
    return bool(row and not same(db,key,row[0],revision))

def restore(db,key,current,target,actor):
    if same(db,key,current,target):
        return current
    db.execute("""INSERT INTO versions(deck,revision,body,actor)
        SELECT deck,?,body,? FROM versions WHERE deck=? AND revision=?""",(current+1,actor,key,target))
    db.execute("UPDATE decks SET revision=?,undo='[]',redo='[]' WHERE id=?",(current+1,key))
    return current+1

def action(store,key,op,**args):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        meta=db.execute("SELECT revision FROM decks WHERE id=?",(key,)).fetchone()
        check(meta,"幻灯片不存在")
        current=meta[0]
        baseline(db,key,current)
        if op=="settings":
            retention(db,args)
        row=policy(db,key)
        if op=="archive-saved":
            archive(db,row)
            return {}
        elif op in ("leave","discard","restore"):
            if current!=args["base"] or row["revision"]!=args["savedRevision"]:
                raise Conflict("文稿已变化，请重新确认")
            dirty=status(db,key,current)
            if op!="discard" and dirty:
                raise Conflict("请先保存当前修改")
            if op=="discard" and dirty:
                # Never discard a collaborator's edits on behalf of another editor.
                foreign=db.execute("""SELECT 1 FROM versions WHERE deck=? AND revision>(
                    SELECT max(x.revision) FROM versions x JOIN versions base ON base.deck=x.deck AND base.revision=?
                    WHERE x.deck=? AND x.body=base.body) AND actor!=?
                    AND body!=(SELECT p.body FROM versions p WHERE p.deck=versions.deck AND p.revision=versions.revision-1)
                    LIMIT 1""",(key,row["revision"],key,args["actor"])).fetchone()
                editors=db.execute("SELECT count(*) FROM editor_room_leases WHERE deck=? AND seen>?",
                                   (key,time.time()-180)).fetchone()[0]
                if foreign and editors>1:
                    raise Conflict("包含其他窗口或 Agent 的修改，请先保存或另存为")
                current=restore(db,key,current,row["revision"],"放弃未保存修改")
            if op=="restore":
                target=args["target"]
                check(db.execute("SELECT 1 FROM document_checkpoints WHERE deck=? AND revision=?",(key,target)).fetchone(),"版本已过期")
                archive(db,row)
                current=restore(db,key,current,target,"回滚历史版本")
            else:
                archive(db,row)
        else:
            check(op in ("list","settings"),"未知版本操作")
        versions=[dict(r) for r in db.execute("""SELECT revision,saved_ms,major FROM document_checkpoints
            WHERE deck=? ORDER BY revision DESC""",(key,))]
        changes=[dict(r) for r in db.execute("SELECT revision,actor FROM versions WHERE deck=? ORDER BY revision DESC LIMIT 20",(key,))]
        events=[dict(r) for r in db.execute("""SELECT f.seq,f.action,f.stamp,f.detail FROM file_changes f
            JOIN document_event_ids i ON i.seq=f.seq WHERE i.deck=? ORDER BY f.seq DESC LIMIT 30""",(key,))]
        return dict(versions=versions,changes=changes,events=events,count=row["keep_count"],hours=row["idle_hours"],
                    savedRevision=row["revision"],dirty=status(db,key,current),revision=current)

def cache_files(store,clear=None):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE" if clear else "BEGIN")
        if clear:
            # Increment generation to reject writes from stale, still-open frames.
            db.execute("UPDATE web_page_cache SET items='{}',revision=revision+1 WHERE deck=? AND items!='{}'",(clear,))
        return [dict(r) for r in db.execute("""SELECT d.id,json_extract(v.body,'$.title') title,
          coalesce(w.path,s.path,f.path,'') path,count(c.page) pages,
          coalesce(sum(length(cast(c.items AS blob))),0) bytes FROM decks d
          JOIN versions v ON v.deck=d.id AND v.revision=d.revision
          LEFT JOIN working_files w ON w.deck=d.id LEFT JOIN source_locations s ON s.deck=d.id
          LEFT JOIN disk_locations f ON f.deck=d.id
          LEFT JOIN web_page_cache c ON c.deck=d.id AND c.items!='{}'
          GROUP BY d.id ORDER BY bytes DESC,title,d.id""")]
