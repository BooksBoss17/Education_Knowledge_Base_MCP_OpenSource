"""Managed Qwen worker; model lifetime ends when the queue releases its GPU slot."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from retrieval_index import index_root,scope_list
from embedding_api import open_api
from retrieval_vectors import QUERY_PREFIX,build_vectors,recipe

def maintain_vectors(client,ws,model_path,scope,payload):
    from index_maintenance import state
    from embedding_api import settings
    from retrieval_vectors import PROGRAM
    root=index_root(ws)
    status=state(ws,root,scope,model_path)
    if status["lexical"]!="ready" or status["version"]!=payload["version"] or status.get("recipe")!=payload["recipe"]:
        return {"superseded":True}
    local=not settings(model_path).get("endpoint")
    limit=payload["max_new_vectors"]
    first_commit=None
    next_poll=0
    def should_yield(encoded):
        nonlocal first_commit,next_poll
        now=time.monotonic()
        if first_commit is None:
            first_commit=now
        elapsed=now-first_commit
        if elapsed>=90:
            return True
        if now>=next_poll:
            next_poll=now+2
            waiting=client.list(states=["QUEUED","WAITING_RESOURCES"],limit=20)
            for job in waiting:
                if job["program_id"]==PROGRAM and (job["payload"].get("action")=="query" or encoded>=128 or elapsed>=60):
                    return True
        return False
    with open_api(model_path) as api:
        result=build_vectors(root,scope,status["recipe"],api.encode,
                             budget=4*limit if local else limit,expected_version=payload["version"],
                             yield_checkpoint=should_yield if local else None)
        result["http_calls"]=api.calls
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--manager-job-id",required=True)
    parser.add_argument("--manager-request",type=Path,required=True)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[2]
    helpers=runpy.run_path(str(root/"TOOLS/runtime_manager/bootstrap.py"))
    ctx=helpers["trusted_context"](root)
    path=args.manager_request.resolve(strict=True)
    if not ctx or ctx["job_id"]!=args.manager_job_id or path!=(Path(ctx["home"])/"jobs"/ctx["job_id"]/"request.json").resolve():
        raise ValueError("Unexpected managed request")
    job=json.loads(path.read_text(encoding="utf8"))
    payload=job["payload"]
    model_path=root/"MODELS/Qwen3-Embedding-4B"
    if payload["action"] in {"refresh","maintain"}:
        from index_maintenance import PROGRAM, refresh, schedule, state
        from atomic_files import atomic_json
        from retrieval_vectors import PROGRAM as EMBEDDING
        _,_,Client,_,_=helpers["runtime"](root)
        client=Client(ctx["home"])
        ws=Path(job["workspace"])
        if payload["action"]=="refresh":
            if job["program_id"]!=PROGRAM:
                raise ValueError("Incorrect maintenance registration")
            output=refresh(client,ws,payload,model_path)
        else:
            if job["program_id"]!=EMBEDDING:
                raise ValueError("Incorrect embedding registration")
            scope,=scope_list(payload["scope"])
            output=maintain_vectors(client,ws,model_path,scope,payload)
            output["next"]=schedule(client,ws,scope,"both",model_path)
        atomic_json(path.parent/"index-result.json",output)
        return
    identity=recipe(model_path)
    if payload["recipe"]!=identity:
        raise ValueError("Embedding configuration changed")
    os.environ["HF_HUB_OFFLINE"]="1"
    with open_api(model_path) as api:
        if payload["action"]=="build":
            budget=payload.get("max_new_vectors",64)
            if type(budget)!=int or not 1<=budget<=512:
                raise ValueError("Expected build slice of 1 to 512 new vectors")
            output=[]
            for scope in scope_list(payload["scope"]):
                if budget==0:
                    output.append(dict(scope=scope,encoded=0,complete=False,deferred=True))
                    continue
                part=build_vectors(index_root(job["workspace"]),scope,identity,api.encode,budget=budget)
                output.append(part)
                budget-=part["encoded"]
        elif payload["action"]=="query":
            queries=payload["queries"]
            if not isinstance(queries,list) or not 1<=len(queries)<=64 or any(not isinstance(q,str) or not 1<=len(q)<=2048 for q in queries):
                raise ValueError("Invalid query batch")
            output=[]
            for i in range(0,len(queries),8):
                output.extend(api.encode([QUERY_PREFIX+q for q in queries[i:i+8]]).tolist())
        else:
            raise ValueError("Unknown embedding action")
        calls=api.calls
    from atomic_files import atomic_json
    atomic_json(path.parent/"embedding-result.json",{"recipe":identity,"output":output,"http_calls":calls})

if __name__=="__main__":
    main()
