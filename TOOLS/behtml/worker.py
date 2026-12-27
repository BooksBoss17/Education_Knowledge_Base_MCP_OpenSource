"""Invoked exclusively by the local EKB run manager."""
from pathlib import Path
import sys,runpy,json,argparse
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--manager-request',required=True,type=Path)
    ap.add_argument('--manager-job-id',required=True)
    a=ap.parse_args()
    directory=Path(__file__).resolve().parent
    install=directory.parents[1]
    sys.path.insert(0,str(directory.parent))
    from behtml.jobs import process,PROGRAM
    from behtml.foundation import atomic,dump,need
    runtime=runpy.run_path(str(install/'TOOLS/runtime_manager/bootstrap.py'))
    ctx=runtime['trusted_context'](install)
    req=a.manager_request.resolve(strict=True)
    need(ctx and ctx['job_id']==a.manager_job_id and
         req==(Path(ctx['home'])/'jobs'/ctx['job_id']/'request.json').resolve(strict=True),"非受管预览请求")
    job=json.loads(req.read_bytes())
    need(job['program_id']==PROGRAM,'程序身份错误')
    if any(s.get('large_document') for s in job['payload']['entries']):
        budget=job['requirement']
        need(budget['extra_private_bytes']>=7*1024**3 and budget['extra_physical_bytes']>=6*1024**3,
             '大文档须通过资源管理器的额外准入')
    outcome=process(Path(job['workspace']),job['payload']['entries'],a.manager_job_id)
    atomic(req.parent/'behtml-result.json',dump(outcome).encode())
if __name__=='__main__':main()
