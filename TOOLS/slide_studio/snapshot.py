import base64
import os
from pathlib import Path
import subprocess
import tempfile
from ppt_fonts import font_css
import time
import json
from functools import lru_cache
from threading import Lock

from deck import blank, check
from portable import ROOT
from motion import player_script
from store import dump


def snapshot(store, id, slide, step=None, reference=False, revision=None):
    if revision is None:
        deck = store.state(id)["deck"]
    else:
        check(type(revision) is int and revision >= 0, "无效的快照版本")
        with store.db() as db:
            deck = store.version(db, id, revision)
    page = deck["slides"][slide]
    if reference:
        check(page.get("reference"), "此页没有 WPS 参考图")
        with store.db() as db:
            return db.execute(
                "SELECT content FROM assets WHERE id=?", (page["reference"],)
            ).fetchone()[0]
    deck.update(order=[slide], slides={slide: page})
    with store.db() as db:
        assets = store.pack_deck(db, deck)["assets"]
    width = 1200
    return render_image(deck,assets,step,width,round(width * deck["height"] / deck["width"]))


poster_lock = Lock()


def component_poster(store, key, page, target, revision):
    with store.db() as db:
        doc = store.version(db,key,revision)
    obj = doc["slides"][page]["elements"][target]
    check(obj["type"]=="component","请选择互动组件")
    actions=obj.get("actions",[])
    start=next((a for a in actions if a.lower() in {"play","start","播放","启动","开始"}),None)
    refs = obj.get("dependencies", [])
    assets = {}
    if refs:
        subset = {"slides":{"p":{"elements":{"obj":{"dependencies":refs}}}}}
        with store.db() as db:
            assets = store.pack_deck(db, subset)["assets"]
    with poster_lock:
        return render_poster(obj["html"],dump(obj.get("parameters",{})),obj["w"],obj["h"],
                             doc["slides"][page]["background"],start,dump(refs),tuple(assets.items()))


@lru_cache(maxsize=8)
def render_poster(html, parameters, width, height, background, start, refs="[]", assets=()):
    deck = blank("组件预览")
    deck.update(width=width,height=height)
    page = deck["slides"]["p1"]
    page.update(background=background,order=["preview"],elements={"preview":dict(type="component",
        name="组件预览",x=0,y=0,w=width,h=height,rotation=0,html=html,parameters=json.loads(parameters))})
    scale=min(1.5,1000/max(width,height))
    if start:
        page["steps"]=[dict(target="preview",effect="component",action=start,trigger="with",duration=0,delay=0)]
    if assets:
        page["elements"]["preview"]["dependencies"] = json.loads(refs)
    return render_image(deck,dict(assets),0 if start else None,max(1,round(width*scale)),max(1,round(height*scale)),fixed_viewport=True)


def render_image(deck, assets, step, w, h, *, fixed_viewport=False):
    candidates = [
        Path(os.getenv(env, ".")) / suffix
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
        for suffix in (
            "Google/Chrome/Application/chrome.exe",
            "Microsoft/Edge/Application/msedge.exe",
        )
    ]
    exe = next((p for p in candidates if p.is_file()), None)
    check(exe, "快照需要本机 Chrome 或 Edge")
    with tempfile.TemporaryDirectory(
        prefix="classpage-render-", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        html = root / "page.html"
        target = root / "shot.png"
        pack = dump([deck, assets, step]).replace("<", "\\u003c")
        html.write_text(
            "<!doctype html><meta charset=utf-8><style>"
            + (ROOT / "ui/player.css").read_text("utf8")
            + font_css(deck)
            + (f"#h{{width:{w}px;height:{h}px;right:auto;bottom:auto}}" if fixed_viewport else "")
            + "</style><main class=show-stage id=h><div id=c></div></main><script>"
            + player_script()
            + "</script><script>const [d,a,s]="
            + pack
            + ";globalThis.KeyeDeckFonts?.activate(d,k=>a[k]);const p=d.slides[d.order[0]];Classpage.mount(c,d,p,k=>a[k],true);Classpage.fit(c,h,d);new ResizeObserver(()=>Classpage.fit(c,h,d)).observe(h);if(s!==null)Classpage.animate(c,p,s,true,true);</script>",
            "utf8",
        )
        subprocess.run(
            [
                str(exe),
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--no-first-run",
                "--force-device-scale-factor=1",
                "--user-data-dir=" + str(root / "profile"),
                f"--window-size={w},{h}",
                "--screenshot=" + str(target),
                "--virtual-time-budget=1500",
                html.as_uri(),
            ],
            capture_output=True,
            timeout=60,
            check=True,
        )
        for _ in range(100):
            if target.is_file():
                data = target.read_bytes()
                if data.endswith(b"IEND\xaeB`\x82"):
                    return data
            time.sleep(0.1)
        raise ValueError("浏览器未写出完整 PNG")
