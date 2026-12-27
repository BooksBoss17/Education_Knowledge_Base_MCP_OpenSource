"""Library-wide, read-only view of Agent bindings and currently enabled desktop API workers."""
import time

# Workers refresh their non-secret presence independently of slow model calls.
RENEW_SECONDS = 10
LEASE_SECONDS = 45
SCHEMA = """
CREATE TABLE IF NOT EXISTS api_model_presence(
 instance TEXT PRIMARY KEY, deck TEXT NOT NULL, model TEXT NOT NULL, expires REAL NOT NULL);
CREATE TRIGGER IF NOT EXISTS forget_api_presence AFTER DELETE ON decks BEGIN
 DELETE FROM api_model_presence WHERE deck=OLD.id;
END;
"""

def publish(store, instance, deck, model, *, heartbeat=False):
    with store.db() as db:
        if heartbeat:
            # Leave the HTTP accept loop responsive if another window holds the writer lock.
            db.execute("PRAGMA busy_timeout=50")
        now=time.time()
        db.execute("DELETE FROM api_model_presence WHERE expires<=?", (now,))
        if model:
            db.execute("""INSERT INTO api_model_presence(instance,deck,model,expires)
                SELECT ?,id,?,? FROM decks WHERE id=?
                ON CONFLICT(instance) DO UPDATE SET deck=excluded.deck,model=excluded.model,expires=excluded.expires""",
                (instance,model,now+LEASE_SECONDS,deck))
        else:
            db.execute("DELETE FROM api_model_presence WHERE instance=?", (instance,))

def overview(store):
    now=time.time()
    with store.db() as db:
        rows=db.execute("""WITH links AS (
            SELECT deck,CASE WHEN wake_endpoint LIKE 'private:%' THEN 'private' ELSE 'agent' END AS kind,state,host,label,id AS link FROM session_links
              WHERE state='bound' OR (state='pairing' AND expires>?)
            UNION ALL
            SELECT deck,'api','enabled','API',model,NULL FROM api_model_presence WHERE expires>?
        )
        SELECT d.id,json_extract(v.body,'$.title') AS title,
               coalesce(nullif(w.path,''),nullif(s.path,''),f.path,'') AS path,
               l.kind,l.state,l.host,l.label,l.link
        FROM links l JOIN decks d ON d.id=l.deck JOIN versions v ON v.deck=d.id AND v.revision=d.revision
        LEFT JOIN working_files w ON w.deck=d.id LEFT JOIN source_locations s ON s.deck=d.id
        LEFT JOIN disk_locations f ON f.deck=d.id
        ORDER BY title COLLATE NOCASE,path,d.id,l.kind,l.host,l.label,l.state""",(now,now))
        files={}
        for row in rows:
            key=row["id"]
            if key not in files:
                files[key]=dict(id=key,title=row["title"],path=row["path"],connections=[])
            files[key]["connections"].append(dict(kind=row["kind"],state=row["state"],
                                                 host=row["host"] or "",label=row["label"] or ""))
            if row["link"] and row["state"]=="bound":
                files[key]["connections"][-1]["link"]=row["link"]
        return list(files.values())
