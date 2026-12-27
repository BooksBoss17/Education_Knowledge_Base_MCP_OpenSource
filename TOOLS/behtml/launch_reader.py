"""Open the same local teacher reader without needing a model or a chat session."""
from __future__ import annotations
import argparse,json,sys,time,webbrowser
from pathlib import Path

def main():
    p=argparse.ArgumentParser(description='本机教育知识库阅读')
    p.add_argument('--workspace',type=Path,help='已初始化的教学空间根目录')
    p.add_argument('--check',action='store_true')
    args=p.parse_args()
    install=Path(__file__).resolve().parents[2]
    sys.path.insert(0,str(install/'TOOLS'))
    import runpy
    check=runpy.run_path(str(install/'TOOLS/bemarkdown/engine.py'))
    wanted=Path(check['selected_python'](install/'TOOLS/bemarkdown')).resolve(strict=True)
    if wanted!=Path(sys.executable).resolve():raise ValueError('请使用随附的阅读启动脚本。')
    from behtml.catalog import Catalog
    from behtml.foundation import root,inside,need
    from behtml.reader import Reader
    from behtml import VERSION
    workspace=args.workspace or (install.parent/'Education_Knowledge_Base')
    base=root(workspace.absolute())
    need(inside(base,'.education-mcp','workspace.json').is_file(),'请指定已有的教学空间')
    catalog=Catalog(base)
    reader=Reader(base)
    try:
        grant=reader.library()
        if args.check:
            import urllib.request
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(grant['url'],timeout=8)as r:
                assert '教育知识库' in r.read().decode()
            print(json.dumps(dict(version=VERSION,**catalog.summary()),ensure_ascii=False))
            return
        if not webbrowser.open(grant['url'],new=2):
            print('请在本机浏览器打开',grant['url'])
        expires=grant['expires']
        print('本机阅读已启动。保持此窗口开启，入口约 30 分钟后失效。按 Ctrl+C 结束阅读。')
        while time.time()<expires:
            time.sleep(min(max(0,expires-time.time()),5))
            with reader.lock:
                expires=max([expires]+[t['expires']for t in reader.grants.values()])
    except KeyboardInterrupt:pass
    finally:reader.close()

if __name__=='__main__':
    main()
