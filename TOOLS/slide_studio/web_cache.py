"""Device-local Web Storage for one imported HTML page. Independent of deck revisions and exports."""
import hashlib
import hmac
import json
import re

from deck import check

SCHEMA = """
CREATE TABLE IF NOT EXISTS web_page_cache(
    deck TEXT, page TEXT, asset TEXT, revision INTEGER NOT NULL, items TEXT NOT NULL,
    PRIMARY KEY(deck,page,asset)
);
CREATE TRIGGER IF NOT EXISTS delete_web_page_cache AFTER DELETE ON decks BEGIN
    DELETE FROM web_page_cache WHERE deck=OLD.id;
END;
"""
SCOPE = r"([a-f0-9]{32})/([A-Za-z0-9_-]{1,80})/([a-f0-9]{64})"
ROUTE = re.compile(r"/web-cache/" + SCOPE + r"/([a-f0-9]{64})")
QUOTA = 5 * 1024 * 1024


def signature(secret, scope):
    message = ("web-cache/v1/" + "/".join(scope)).encode("ascii")
    return hmac.new(secret.encode("ascii"),message,hashlib.sha256).hexdigest()


def open_page(store, secret, deck, page, asset):
    scope=(deck,page,asset)
    check(all(isinstance(s,str) for s in scope) and re.fullmatch(SCOPE,"/".join(scope)), "网页缓存范围无效")
    with store.db() as db:
        row=db.execute("""SELECT v.body FROM versions v JOIN decks d ON d.id=v.deck AND d.revision=v.revision
                          WHERE d.id=?""",(deck,)).fetchone()
        check(row and json.loads(row[0])["slides"].get(page,{}).get("webPage")==asset, "当前页没有这份网页")
        saved=db.execute("SELECT revision,items FROM web_page_cache WHERE deck=? AND page=? AND asset=?",scope).fetchone()
    return {"path":"/web-cache/"+"/".join(scope)+"/"+signature(secret,scope),
            "revision":saved[0] if saved else 0, "items":json.loads(saved[1]) if saved else {}}


def apply(store, scope, command):
    op=command.get("op")
    check(op in ("version","set","remove","clear"), "缓存操作无效")
    with store.db() as db:
        if op=="version":
            row=db.execute("SELECT revision FROM web_page_cache WHERE deck=? AND page=? AND asset=?",scope).fetchone()
            return {"revision":row[0] if row else 0}
        revision=command.get("revision")
        check(type(revision) is int and revision>=0, "缓存版本无效")
        db.execute("BEGIN IMMEDIATE")
        check(db.execute("SELECT 1 FROM decks WHERE id=?",scope[:1]).fetchone(), "幻灯片已删除")
        row=db.execute("SELECT revision,items FROM web_page_cache WHERE deck=? AND page=? AND asset=?",scope).fetchone()
        current=row[0] if row else 0
        if current!=revision:
            return {"conflict":True,"revision":current}
        items=json.loads(row[1]) if row else {}
        key=command.get("key")
        if op=="clear":
            items.clear()
        else:
            check(isinstance(key,str), "缓存键无效")
            if op=="remove":
                items.pop(key,None)
            else:
                value=command.get("value")
                check(isinstance(value,str), "缓存值无效")
                items[key]=value
        # JSON ASCII escaping also supports isolated UTF-16 surrogates from JavaScript.
        if len(items)>32768 or sum(len(s.encode("utf-16-le","surrogatepass")) for pair in items.items() for s in pair)>QUOTA:
            return {"quota":True}
        db.execute("INSERT OR REPLACE INTO web_page_cache VALUES(?,?,?,?,?)",
                   (*scope,current+1,json.dumps(items,separators=(",",":"))))
        return {"revision":current+1}
