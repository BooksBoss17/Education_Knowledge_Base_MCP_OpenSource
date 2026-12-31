"""Windows managed CLI smoke with synthetic inputs and a loopback model fixture."""
from pathlib import Path
from io import BytesIO
import importlib.util,json,os,runpy,subprocess,sys,tempfile,threading,time,uuid,zipfile
from PIL import Image
import fitz
from bemarkdown.local_model_server import create_server
from bemarkdown.pdf.local_model_api import decoded_image,SCHEMA
ROOT=Path(__file__).resolve().parents[1]


def backend(payload):
    items=[]
    for item in payload['items']:
        with Image.open(BytesIO(decoded_image(item))) as im:w,h=im.size
        row={'id':item['id']}
        if payload['role']=='layout':row['regions']=[{'label':'text','bbox':[0,0,w,h],'reading_order':0}]
        else:row['text']='MANAGED_API_FIXTURE'
        items.append(row)
    return {**payload,'items':items,'released':True,'identity':{'model_id':'synthetic-fixture','model_fingerprint':'b'*64}}


class SmokeDirectory(tempfile.TemporaryDirectory):
    """Wait briefly for a Windows sharing violation when closing the isolated test."""
    def cleanup(self):
        deadline = time.monotonic() + 5
        while True:
            try:
                return super().cleanup()
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32 or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


def main():
    assert os.name=='nt','Managed MCP is Windows-only'
    server=create_server(('127.0.0.1',0),backend,token='managed-fixture-token')
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    config=ROOT/'.local/model-api.json';previous=config.read_bytes() if config.exists() else None
    try:
        with SmokeDirectory() as tmp:
            tmp=Path(tmp);env=os.environ.copy();env['EKB_RUN_MANAGER_HOME']=str(tmp/'manager');env['SMOKE_TOKEN']='managed-fixture-token'
            config.write_text(json.dumps({'schema':SCHEMA,'roles':{role:{'url':f'http://127.0.0.1:{server.server_port}/v1/{role}','token_env':'SMOKE_TOKEN'} for role in ['layout','formula','table','text']}}),'utf8')
            image=tmp/'image.png';Image.new('RGB',(160,80),'white').save(image)
            pdf=tmp/'page.pdf'
            with fitz.open() as document:
                page=document.new_page(width=160,height=80);page.insert_text((10,30),'Synthetic test');document.save(pdf)
            from docx import Document
            native=tmp/'native.docx';d=Document();d.add_paragraph('Native text preserved');d.save(native)
            screenshots=tmp/'screenshots.docx';d=Document();d.add_picture(str(image));d.save(screenshots)
            try:
                for source in [native,image,pdf,screenshots]:
                    command=[sys.executable,'-I','-X','utf8',str(ROOT/'TOOLS/bemarkdown/convert.py'),'--source',str(source),'--output-root',str(tmp/'out'),'--mcp-root',str(ROOT),'--json']
                    result=subprocess.run(command,env=env,capture_output=True,text=True,encoding='utf8',timeout=90)
                    if result.returncode:raise RuntimeError(result.stdout+'\n'+result.stderr)
                    value=json.loads(result.stdout);assert value['success'],value
                # MCP transport initialization/listing needs no vision challenge.
                proc=subprocess.Popen([sys.executable,'-I','-X','utf8',str(ROOT/'TOOLS/education_mcp/launch.py'),'--mcp-root',str(ROOT),'--workspace',str(tmp/'workspace')],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf8')
                jobs = []
                def rpc(method, *, expect_error=False, **params):
                    request = {'jsonrpc':'2.0','id':1,'method':method,'params':params}
                    proc.stdin.write(json.dumps(request)+'\n')
                    proc.stdin.flush()
                    response = json.loads(proc.stdout.readline())['result']
                    assert bool(response.get('isError')) == expect_error, response
                    return response

                def run_action(action, task, **fields):
                    result = rpc('tools/call',name='runtime_jobs',arguments=dict(action=action,task_run_id=task,**fields))
                    return json.loads(result['content'][0]['text'])

                def finish(task, outcome):
                    result = run_action('end',task,outcome=outcome)
                    deadline = time.monotonic()+15
                    while result['state'] == 'CLOSING':
                        assert time.monotonic()<deadline
                        time.sleep(.25)
                        result = run_action('inspect',task)
                    return result

                try:
                    initialization = rpc('initialize',protocolVersion='2025-11-25',capabilities={},clientInfo={'name':'public-smoke','version':'1'})
                    version = initialization["serverInfo"]["version"]
                    assert f"mcp-v{version}" == json.loads((ROOT / "RELEASE_MANIFEST.json").read_bytes())["release_id"]
                    tools = {t['name']: t for t in rpc('tools/list')['tools']}
                    studio = json.loads((ROOT/"TOOLS/slide_studio/plugin/tools.json").read_bytes())
                    studio_names = {x["name"] for x in studio}
                    assert len(studio_names)==14
                    assert set(tools) == studio_names | {
                        'bemarkdown_convert',
                        'bemarkdown_convert_image',
                        'bemarkdown_info',
                        'bemarkdown_read',
                        'bemarkdown_review',
                        'bemarkdown_source',
                        'bemarkdown_status',
                        'bemarkdown_vision',
                        'knowledge_workspace', 'knowledge_search', 'knowledge_open', 'knowledge_index',
                        'knowledge_catalog', 'knowledge_questions', 'knowledge_taxonomy',
                        'behtml_convert', 'behtml_status', 'behtml_open', 'behtml_export',
                        'exercise_import',
                        'checklist_import',
                        'import_batch',
                        'runtime_jobs',
                        'speech_transcribe',
                        'bilibili_search',
                        'bilibili_download',
                        'runtime_monitor',
                        'textbook_import',
                    }
                    for tool, arguments in [('bilibili_search', dict(title='physics')), ('speech_transcribe', dict(action='start',source='unused.mp4'))]:
                        unavailable = rpc('tools/call', expect_error=True, name=tool, arguments=arguments)
                        assert 'setup_video.py' in unavailable['content'][0]['text'], unavailable
                    for args in [dict(name='knowledge_workspace', arguments={'action':'summary'}),dict(name='knowledge_index', arguments={'action':'status','scope':['notes'],'target':'lexical'})]:
                        result=rpc('tools/call',**args)
                        assert not result.get('isError'),result
                        payload=json.loads(result['content'][0]['text'])
                        assert 'total_files' in payload or len(payload['categories'])==1
                    for retired in ('textbook_organize', 'bemarkdown_review_context'):
                        response = rpc('tools/call', expect_error=True, name=retired, arguments={})
                        assert 'Unknown tool' in response['content'][0]['text']
                    assert 'source_view' not in tools['bemarkdown_source']['inputSchema']['properties']
                    assert 'issues' not in tools['bemarkdown_read']['inputSchema']['properties']['kind']['enum']
                    replacements = tools['bemarkdown_review']['inputSchema']['properties']['replacements']
                    assert set(replacements['items']['properties']) == {'old', 'new', 'source_evidence'}
                    bootstrap = runpy.run_path(str(ROOT/'TOOLS/runtime_manager/bootstrap.py'))
                    _, programs = bootstrap['registry'](ROOT, sys.executable)
                    assert set(programs) == {'education-convert', 'native-convert', 'education-source-image', 'knowledge-index-refresh', 'behtml-render'}
                    assert programs['behtml-render']['resource_kind'] == 'cpu'
                    assert programs['behtml-render']['script'].endswith('worker.py')
                    assert programs['education-source-image']['resource_kind'] == 'cpu'
                    assert all(programs[name]['gpu_key'] == 'EXTERNAL_API' for name in ('education-convert','native-convert'))
                    assert all(row['requirement']['extra_gpu_mib'] == 0 for row in programs.values())
                    a, b = uuid.uuid4().hex, uuid.uuid4().hex
                    for task in (a,b):
                        jobs.append(task)
                        assert run_action('begin',task)['state'] == 'OPEN'
                    capture = run_action('inspect',a)['capture_id']
                    assert capture == run_action('inspect',b)['capture_id']
                    rpc('tools/call',name='knowledge_workspace',arguments={'action':'inspect','task_run_id':a})
                    caps = run_action('capacity', a)
                    assert caps['schema']=='ekb-adaptive-capacity-v1' and caps['cpu_logical']>0
                    token = uuid.uuid4().hex
                    deadline = time.monotonic()+45
                    while not run_action('claim_agent',a,agent_lease_id=token,work_key="fixture")['granted']:
                        assert time.monotonic()<deadline
                        time.sleep(.25)
                    assert run_action('inspect',a)['agents']['active'][0]['id']==token
                    run_action('release_agent',a,agent_lease_id=token)
                    inspected=run_action('inspect',a,agent_lease_id=token)
                    assert inspected['agent_lease']['state']=='RELEASED'
                    assert inspected['service_identity']['version']==initialization['serverInfo']['version']
                    assert 'claim_agent' in inspected['service_identity']['runtime_jobs_actions']
                    first = finish(a,'complete')
                    assert first['state']=='COMPLETED' and not first['receipt']['monitor']['released_here']
                    second = finish(b,'pause')
                    assert second['state']=='PAUSED' and second['receipt']['monitor']['released_here']
                    assert run_action('resume',b)['capture_id'] != capture
                    assert finish(b,'complete')['state']=='COMPLETED'
                finally:
                    try:
                        for task in jobs:
                            if run_action('inspect',task)['state']=='OPEN':
                                finish(task,'cancel')
                    finally:
                        proc.stdin.close()
                        assert proc.wait(timeout=30)==0, proc.stderr.read()
                print(json.dumps({'managed_inputs':4,'mcp_initialize_and_tools':True,'shared_task_monitor_and_closeout':True,
                                  'local_gpu_required':False,'model_fixture_only':True}))
            finally:
                boot=runpy.run_path(str(ROOT/'TOOLS/runtime_manager/bootstrap.py'));_,_,Client,_,identity=boot['runtime'](ROOT)
                client=Client(tmp/'manager')
                try:current=client.ping()
                except Exception:pass
                else:
                    assert not client.list(states=['RUNNING','STARTING','QUEUED','WAITING_RESOURCES'])
                    client.shutdown()
                    deadline=time.monotonic()+15
                    while identity(current['identity']['pid'])==current['identity']:
                        assert time.monotonic()<deadline;time.sleep(.1)
    finally:
        if previous is None:config.unlink(missing_ok=True)
        else:config.write_bytes(previous)
        server.shutdown();server.server_close();thread.join()


if __name__=='__main__':main()
