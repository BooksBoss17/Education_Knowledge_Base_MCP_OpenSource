"""Installation-local bridge to the per-user persistent execution manager."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def runtime(mcp_root):
    root = Path(mcp_root).resolve(strict=True)
    installed = root / 'TOOLS/runtime_manager'
    if str(installed / 'src') not in sys.path:
        sys.path.insert(0, str(installed / 'src'))
    from ekb_model_runtime.run_manager.client import RunManagerClient, ensure_daemon
    from ekb_model_runtime.run_manager.process import process_identity
    return root, installed, RunManagerClient, ensure_daemon, process_identity




def registry(mcp_root, python):
    root, installed, *_ = runtime(mcp_root)
    import runpy, subprocess
    bridge=runpy.run_path(str(root/'TOOLS/bemarkdown/engine.py'))
    conversion_python=bridge['selected_python'](root/'TOOLS/bemarkdown')
    probe=subprocess.run([str(conversion_python),'-I','-X','utf8','-c',
        "import importlib.util,json;print(json.dumps(importlib.util.find_spec('bemarkdown').origin))"],capture_output=True,text=True,check=True)
    engine_root=Path(json.loads(probe.stdout)).resolve().parent
    policy = engine_root / 'host_memory_policy.py'
    configuration = root / 'TOOLS/bemarkdown/HOST_MEMORY_POLICY.json'
    mode = json.loads(configuration.read_text(encoding='utf-8')).get('mode', 'auto')
    local = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    manifest = json.loads((root/'TOOLS/bemarkdown/TOOL_MANIFEST.json').read_text(encoding='utf-8'))
    programs = {}
    for name, relative in {
        'education-convert': 'education_mcp/managed_worker.py',
        'native-convert': 'runtime_manager/native_worker.py',
    }.items():
        script = root / 'TOOLS' / relative
        if not script.is_file():
            continue
        programs[name] = dict(python=str(conversion_python), script=str(script),
                              script_sha256=sha(script), installed_root=str(root),
                              arguments=['--manager-job-id', '{job_id}', '--manager-request', '{request_path}'],
                              resource_kind='gpu', gpu_key='GPU:0',
                              requirement=dict(extra_private_bytes=128 * 1024**2,
                                               extra_physical_bytes=128 * 1024**2, extra_gpu_mib=0))
        if name in {'education-convert', 'native-convert'}:
            # Bind imported session workers as well as the small registered entry.
            bound = list(engine_root.rglob('*.py')) + list((root/'TOOLS/bemarkdown').glob('*.py'))
            bound += list((root/'TOOLS/education_mcp').glob('*.py'))
            bound += [p for p in (root/'TOOLS/bemarkdown/config/local-model-server.json', root/'.local/model-api.json') if p.is_file()]
            programs[name]['runtime_files'] = {str(p.resolve()): sha(p) for p in sorted(bound)}
        if manifest.get('runtime_route') == 'LOCAL_MODEL_API_V1':
            # One owned job includes the controller, API listener and sequential
            # model subprocesses. Do not enqueue a nested GPU job for each role.
            programs[name]['requirement'] = dict(extra_private_bytes=8*1024**3,
                extra_physical_bytes=8*1024**3, extra_gpu_mib=5120)
    if (root/'.local/model-api.json').is_file():
        policy = root/'TOOLS/runtime_manager/external_resource_policy.py'
        for name in ('education-convert','native-convert'):
            programs[name]['resource_kind']='cpu'
            programs[name]['gpu_key']='EXTERNAL_API'
            programs[name]['requirement']=dict(extra_private_bytes=512*1024**2,extra_physical_bytes=512*1024**2,extra_gpu_mib=0)
    # A review render is CPU-only even when the associated conversion used CUDA.
    source_reader = root / 'TOOLS/education_mcp/source_image_worker.py'
    if source_reader.is_file():
        programs['education-source-image'] = dict(
            python=str(conversion_python), script=str(source_reader), script_sha256=sha(source_reader),
            installed_root=str(root), resource_kind='cpu',
            requirement=dict(extra_private_bytes=512 * 1024**2, extra_physical_bytes=512 * 1024**2, extra_gpu_mib=0),
            runtime_files=programs['education-convert']['runtime_files'])
    speech = root / 'TOOLS/speech_transcribe'
    speech_python = root / '.local/runtimes/qwen3-speech-006/Scripts/python.exe'
    local_speech = speech_python.is_file() and all(
        (root/'MODELS'/model/'MODEL_MANIFEST.json').is_file()
        for model in ('Qwen3-ASR-1.7B','Qwen3-ForcedAligner-0.6B'))
    api_python = root / '.local/runtimes/speech-api-v1/Scripts/python.exe'
    if api_python.is_file() and (root/'.local/speech-api.json').is_file():
        speech_python, local_speech = api_python, False
    if (speech/'worker.py').is_file() and (local_speech or speech_python == api_python):
        script = speech/'worker.py'
        bindings = [speech / name for name in ('RELEASE_MANIFEST.json','requirements.lock',
                    'routing.py','providers.py','providers.json','api_session.py','local_api.py')]
        if local_speech:
            bindings += [root/'MODELS'/model/'MODEL_MANIFEST.json' for model in
                         ('Qwen3-ASR-1.7B','Qwen3-ForcedAligner-0.6B')]
        ram = (8*1024**3 if local_speech else 512*1024**2)
        programs['speech-transcribe'] = dict(
            python=str(speech_python), script=str(script), script_sha256=sha(script), installed_root=str(root),
            arguments=['--manager-job-id','{job_id}','--manager-request','{request_path}'],
            resource_kind='gpu' if local_speech else 'cpu', gpu_key='GPU:0' if local_speech else 'EXTERNAL_API',
            requirement=dict(extra_private_bytes=ram,extra_physical_bytes=ram,extra_gpu_mib=0),
            runtime_files={str(path):sha(path) for path in bindings})
    search_tool = root / 'TOOLS/education_mcp'
    embedding_worker = search_tool / 'retrieval_worker.py'
    maintenance = search_tool / 'index_maintenance.py'
    if maintenance.is_file() and embedding_worker.is_file():
        dependencies=[search_tool/n for n in ('index_maintenance.py','retrieval_sources.py','retrieval_index.py',
                      'retrieval_vectors.py','embedding_api.py','atomic_files.py')]
        programs['knowledge-index-refresh']=dict(python=str(conversion_python),script=str(embedding_worker),
            script_sha256=sha(embedding_worker),installed_root=str(root),resource_kind='cpu',
            requirement=dict(extra_private_bytes=512*1024**2,extra_physical_bytes=512*1024**2,extra_gpu_mib=0),
            runtime_files={str(p):sha(p) for p in dependencies})
    embedding_manifest = root / 'MODELS/Qwen3-Embedding-4B/MODEL_MANIFEST.json'
    embedding_config = root / '.local/knowledge-embedding.json'
    route = json.loads(embedding_config.read_text(encoding='utf8')) if embedding_config.is_file() else {}
    if embedding_worker.is_file() and (embedding_manifest.is_file() or route.get('endpoint')):
        bindings = [search_tool / name for name in
                    ('retrieval_sources.py', 'retrieval_index.py', 'retrieval_vectors.py', 'embedding_api.py', 'embedding_server.py', 'atomic_files.py')]
        bindings += [p for p in (embedding_config,embedding_manifest,maintenance) if p.is_file()]
        local_gpu = not route.get('endpoint') and route.get('device') in {'cuda','cuda-desktop'}
        programs['knowledge-embedding'] = dict(
            python=str(conversion_python), script=str(embedding_worker), script_sha256=sha(embedding_worker),
            installed_root=str(root), resource_kind='gpu' if local_gpu else 'cpu', gpu_key='GPU:0',
            requirement=dict(extra_private_bytes=(1 if route.get('endpoint') else 17)*1024**3,
                             extra_physical_bytes=(1 if route.get('endpoint') else 10)*1024**3,
                             extra_gpu_mib=(10240 if route.get('device')=='cuda-desktop' else 6144) if local_gpu else 0),
            runtime_files={str(p):sha(p) for p in bindings})
        if not route.get('endpoint'):
            programs['knowledge-embedding']['exclusive_slot']='local-qwen3-embedding-4b'
            if route.get('device')=='cuda-desktop':
                programs['knowledge-embedding'].update(preload_gpu_mib=13312,preload_ram_mib=16384)
    # Register the CPU-only preview worker separately from OCR/embedding. Do not
    # recurse into a GPU job. Bound files are verified by the manager at launch.
    preview = root / 'TOOLS/behtml'
    renderer = preview / 'worker.py'
    if renderer.is_file():
        preview_files = sorted(preview.glob('*.py')) + sorted((preview/'rendering').glob('*.py'))
        for conf in (preview/'RELEASE_MANIFEST.json', root/'.local/behtml.json'):
            if conf.is_file():
                preview_files.append(conf)
        programs['behtml-render'] = dict(
            python=str(conversion_python), script=str(renderer), script_sha256=sha(renderer),
            installed_root=str(root), resource_kind='cpu', exclusive_slot='behtml-local-formatter',
            requirement=dict(extra_private_bytes=3*1024**3, extra_physical_bytes=2*1024**3, extra_gpu_mib=0),
            runtime_files={str(p.resolve()): sha(p) for p in preview_files})
        for name in ('education-convert', 'education-source-image'):
            if name in programs:
                programs[name]['runtime_files'].update(programs['behtml-render']['runtime_files'])
    value = dict(schema='ekb-run-manager-registry-v1', programs=programs, adaptive_dispatch=True,
                 resource_policy=dict(module_path=str(policy), sha256=sha(policy), gpu_index=0, mode=mode))
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode('utf-8')
    # Runtime absolute paths are generated on this machine, never shipped in a release.
    base = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'EKB/run-manager-registries'
    base.mkdir(parents=True, exist_ok=True)
    target = base / (hashlib.sha256(encoded).hexdigest() + '.json')
    if not target.exists():
        fd, temporary = tempfile.mkstemp(dir=base, suffix='.tmp')
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded)
        for attempt in range(6):
            try:
                os.replace(temporary, target)
                break
            except PermissionError:
                if attempt==5:
                    raise
                time.sleep(.02 * 2**attempt)
    return target, programs


def client(mcp_root, python, workspace, input_roots=()):
    _, _, _, ensure_daemon, _ = runtime(mcp_root)
    path, programs = registry(mcp_root, python)
    result = ensure_daemon(registry_path=path, python=programs['native-convert']['python'])
    result.register_workspace(workspace, program_ids=list(programs), input_roots=input_roots)
    return result


def existing_client(mcp_root):
    _, _, Client, ensure_daemon, _ = runtime(mcp_root)
    connection = Client()
    try:
        connection.ping()
        return connection
    except Exception as exc:
        if not any(code in str(exc) for code in ('DAEMON_NOT_AVAILABLE', 'STALE_DAEMON_IDENTITY', 'Connection', '10061')):
            raise
    path, programs = registry(mcp_root, sys.executable)
    return ensure_daemon(registry_path=path, python=programs['native-convert']['python'])


def trusted_context(mcp_root):
    job = os.environ.get('EKB_MANAGED_JOB_ID')
    home = os.environ.get('EKB_RUN_MANAGER_HOME')
    if not job or not home:
        return None
    _, _, Client, _, identity = runtime(mcp_root)
    current = identity(os.getpid())
    result = Client(home).owns_process(job, current['pid'], current['created'])
    if not result.get('owned'):
        raise RuntimeError('MANAGED_PROCESS_OWNERSHIP_NOT_VERIFIED')
    return dict(job_id=job, home=home, identity=current)


def installation_fingerprint(mcp_root):
    root = Path(mcp_root)
    files = sorted((root / 'TOOLS/education_mcp').glob('*.py'))
    files += [root / 'TOOLS/bemarkdown/ROUTE_MANIFEST.json']
    return hashlib.sha256(json.dumps([(p.name, sha(p)) for p in files],
                                    separators=(',', ':')).encode()).hexdigest()
