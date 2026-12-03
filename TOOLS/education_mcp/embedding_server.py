"""Authenticated loopback embeddings endpoint owned by a single admitted model job."""
import hashlib
import ctypes as ct
from ctypes import wintypes
import hmac
from http.server import BaseHTTPRequestHandler,HTTPServer
import json
from pathlib import Path
import sys
import time

def shell_ready():
    if sys.platform!="win32":
        return True
    import ctypes
    ui=ctypes.windll.user32
    ui.GetShellWindow.restype=ctypes.c_void_p
    window=ui.GetShellWindow()
    if not window:
        return True
    result=ctypes.c_size_t()
    return bool(ui.SendMessageTimeoutW(ctypes.c_void_p(window),0,0,0,2,250,ctypes.byref(result)))

class _PerformanceInfo(ct.Structure):
    _fields_=[("size",wintypes.DWORD)]+[(key,ct.c_size_t) for key in
        ("commit","limit","peak","phys","free","cache","kernel","paged","nonpaged","page_size")]+[
        (key,wintypes.DWORD) for key in ("handles","processes","threads")]

class _DeviceMemory(ct.Structure):
    _fields_=[(key,ct.c_ulonglong) for key in ("total","free","used")]

class DesktopGuard:
    """Check the single desktop GPU and Windows commit headroom before each forward."""
    def __init__(self):
        self.nv=ct.CDLL("nvml.dll" if sys.platform=="win32" else "libnvidia-ml.so.1")
        self.handle=ct.c_void_p()
        count=ct.c_uint()
        if (self.nv.nvmlInit_v2() or self.nv.nvmlDeviceGetCount_v2(ct.byref(count)) or count.value!=1
                or self.nv.nvmlDeviceGetHandleByIndex_v2(0,ct.byref(self.handle))):
            raise RuntimeError("A single monitored NVIDIA GPU is required for cuda-desktop")
        self.blocked_window=None

    def check(self):
        import psutil
        if psutil.virtual_memory().available<8*1024**3 or not shell_ready():
            raise RuntimeError("Desktop shell or available RAM below safety threshold")
        memory=_DeviceMemory()
        if self.nv.nvmlDeviceGetMemoryInfo(self.handle,ct.byref(memory)) or memory.free<4*1024**3:
            raise RuntimeError("Desktop GPU free memory unavailable or below 4 GiB")
        temperature=ct.c_uint()
        if self.nv.nvmlDeviceGetTemperature(self.handle,0,ct.byref(temperature)) or temperature.value>=82:
            raise RuntimeError("Desktop GPU temperature unavailable or above limit")
        if sys.platform=="win32":
            info=_PerformanceInfo()
            info.size=ct.sizeof(info)
            if (not ct.windll.psapi.GetPerformanceInfo(ct.byref(info),info.size)
                    or (info.limit-info.commit)*info.page_size<6*1024**3):
                raise RuntimeError("Insufficient Windows commit headroom for desktop")
            ui=ct.windll.user32
            ui.GetForegroundWindow.restype=ct.c_void_p
            hwnd=ui.GetForegroundWindow()
            result=ct.c_size_t()
            if hwnd and not ui.SendMessageTimeoutW(ct.c_void_p(hwnd),0,0,0,2,250,ct.byref(result)):
                if self.blocked_window==hwnd:
                    raise RuntimeError("Foreground window is unresponsive")
                self.blocked_window=hwnd
            else:
                self.blocked_window=None

    def close(self):
        self.nv.nvmlShutdown()

def load(config):
    print("embedding_api loading libraries",file=sys.stderr,flush=True)
    import psutil
    import torch
    from transformers import AutoModel,AutoTokenizer
    model_path=Path(config["model"])
    desktop=config["device"]=="cuda-desktop"
    gpu=config["device"] in {"cuda","cuda-desktop"}
    GiB=1024**3
    torch.set_num_threads(min(3,torch.get_num_threads()))
    torch.set_num_interop_threads(1)
    manifest=json.loads((model_path/"MODEL_MANIFEST.json").read_text(encoding="utf8"))
    if psutil.virtual_memory().available<16*GiB or not shell_ready():
        raise RuntimeError("Insufficient desktop headroom to load embedding API")
    if gpu:
        if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
            raise RuntimeError("BF16 CUDA unavailable")
        if torch.cuda.mem_get_info()[0] < (13 if desktop else 11)*GiB:
            raise RuntimeError("Insufficient GPU headroom for desktop")
        if desktop:
            guard=DesktopGuard()
            try:
                guard.check()
            finally:
                guard.close()
        stream=torch.cuda.Stream(priority=0)
    device="cuda:0" if gpu else "cpu"
    for entry in manifest["files"]:
        if entry["path"].endswith(".safetensors"):
            print("embedding_api verifying "+entry["path"],file=sys.stderr,flush=True)
        p=(model_path/entry["path"]).resolve(strict=True)
        if not p.is_relative_to(model_path.resolve(strict=True)):
            raise ValueError("Invalid model manifest")
        with p.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=entry["sha256"]:
                raise ValueError("Model manifest hash mismatch")
    tokenizer=AutoTokenizer.from_pretrained(model_path,padding_side="left",local_files_only=True)
    print("embedding_api loading "+device,file=sys.stderr,flush=True)
    model=AutoModel.from_pretrained(model_path,dtype=torch.bfloat16,attn_implementation="sdpa",
                                    device_map={"":device if desktop else "cpu"},local_files_only=True).eval()
    if gpu and not desktop:
        from accelerate import dispatch_model
        # Keep embeddings and the first half of the transformer on the CPU.
        # main_device=cpu keeps CPU-resident blocks executing there.
        placement={name:"cpu" for name,_ in model.named_children() if name!="layers"}
        placement.update({f"layers.{i}":"cuda:0" if i>=len(model.layers)//2 else "cpu"
                          for i in range(len(model.layers))})
        model=dispatch_model(model,device_map=placement,main_device="cpu")
    if gpu:
        resident=sum(p.numel()*p.element_size() for p in model.parameters() if p.is_cuda)
        if (desktop and not all(p.is_cuda for p in model.parameters())) or (not desktop and not 0<resident<=5*GiB):
            raise RuntimeError("Unexpected GPU model residency")
        print(f"embedding_api resident_cuda_weights_bytes={resident}",file=sys.stderr,flush=True)
        begin=torch.cuda.Event(enable_timing=True)
        end=torch.cuda.Event(enable_timing=True)
        if not desktop:
            model.layers[len(model.layers)//2].register_forward_pre_hook(lambda *args:begin.record(stream))
            model.layers[-1].register_forward_hook(lambda *args:end.record(stream))
    microbatch=1 if desktop else 2
    not_before=0.
    def encode(texts):
        nonlocal not_before
        rows=[]
        for i in range(0,len(texts),microbatch):
            if gpu:
                time.sleep(max(0.,not_before-time.monotonic()))
            if (psutil.virtual_memory().available < (8 if desktop else 6)*GiB or not shell_ready()
                    or gpu and torch.cuda.mem_get_info()[0]<(4 if desktop else 3)*GiB):
                raise RuntimeError("Desktop resource pressure; resume from last committed batch")
            started=time.monotonic()
            values=tokenizer(texts[i:i+microbatch],padding=True,truncation=True,max_length=512,return_tensors="pt")
            from contextlib import nullcontext
            with torch.inference_mode(), (torch.cuda.stream(stream) if gpu else nullcontext()):
                if gpu:
                    stream.wait_stream(torch.cuda.default_stream(device))
                if desktop:
                    values=values.to(device)
                    begin.record(stream)
                x=model(**values,use_cache=False).last_hidden_state[:,-1].float()
                normalized=torch.nn.functional.normalize(x,p=2,dim=1)
                if desktop:
                    end.record(stream)
                rows.extend(normalized.cpu().tolist())
            if gpu:
                end.synchronize()
                # Charge the measured CUDA interval; CPU-resident layers already provide idle time.
                span=begin.elapsed_time(end)/1000
                not_before=(time.monotonic()+span*(1/.15-1)) if desktop else started+4*span
        return rows
    return encode

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def do_POST(self):
        if self.path!="/v1/embeddings" or not hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+self.server.token):
            self.send_error(403)
            return
        try:
            n=int(self.headers.get("Content-Length",0))
            if not 0<n<=1024*1024:
                raise ValueError("Bad request length")
            data=json.loads(self.rfile.read(n))
            rows=data["input"]
            if data["model"]!="Qwen3-Embedding-4B" or not isinstance(rows,list) or not 1<=len(rows)<=8 or not all(isinstance(s,str) for s in rows):
                raise ValueError("Invalid embedding request")
            if self.server.encode is None:
                self.server.encode=load(self.server.config)
            vectors=self.server.encode(rows)
            out=json.dumps({"object":"list","model":data["model"],"data":[dict(index=i,embedding=v,object="embedding") for i,v in enumerate(vectors)]}).encode()
        except (RuntimeError,ValueError,KeyError) as exc:
            print(str(exc),file=sys.stderr,flush=True)
            self.send_error(503 if isinstance(exc,RuntimeError) else 400)
            return
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(out)))
        self.end_headers()
        self.wfile.write(out)

if __name__=="__main__":
    config=json.loads(sys.stdin.buffer.readline())
    with HTTPServer(("127.0.0.1",0),Handler) as server:
        server.token=config["token"]
        server.config=config
        server.encode=None
        ready=Path(config["ready"])
        tmp=ready.with_suffix(".tmp")
        tmp.write_text(str(server.server_port),encoding="ascii")
        tmp.replace(ready)
        server.timeout=.25
        while ready.is_file():
            server.handle_request()
