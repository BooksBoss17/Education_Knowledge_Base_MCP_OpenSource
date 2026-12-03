"""Use the installed execution manager for both offline builds and online query encoding."""
import argparse
import json
from pathlib import Path
import runpy
import sys
import time
from types import SimpleNamespace

from managed_bridge import manager,task_binding
from retrieval_index import CATEGORIES,scope_list
from retrieval_vectors import PROGRAM,recipe

ACTIVE={"QUEUED","WAITING_RESOURCES","STARTING","RUNNING","CANCEL_REQUESTED"}

def submit(service,action,identity,**params):
    client=manager(service)
    job=client.submit(PROGRAM,service.workspace,{"action":action,"recipe":identity,**params},
                      config_fingerprint=identity,wait_timeout=180 if action=="query" else 3600,
                      run_timeout=300 if action=="query" else 21600,**task_binding(service))
    while job["state"] in ACTIVE:
        time.sleep(.25 if action=="query" else 1)
        job=client.status(job["job_id"],workspace=service.workspace)
    if job["state"]!="SUCCEEDED":
        raise RuntimeError(f"Embedding job {job['job_id']}: {job['state']} {job.get('error','')}")
    result=json.loads((Path(job["job_folder"])/"embedding-result.json").read_text(encoding="utf8"))
    if result["recipe"]!=identity:
        raise RuntimeError("Embedding result version mismatch")
    return result["output"]

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp-root",type=Path,required=True)
    parser.add_argument("--workspace",type=Path,required=True)
    parser.add_argument("--scope",nargs="+",required=True,choices=CATEGORIES)
    parser.add_argument("--max-new-vectors",type=int,default=64,choices=range(1,513),metavar="1..512")
    args=parser.parse_args()
    ws=args.workspace.resolve(strict=True)
    root=args.mcp_root.resolve(strict=True)
    service=SimpleNamespace(workspace=ws,mcp_root=root,python=sys.executable,allowed=[ws])
    print(json.dumps(submit(service,"build",recipe(root/"MODELS/Qwen3-Embedding-4B"),scope=scope_list(args.scope),max_new_vectors=args.max_new_vectors)))
