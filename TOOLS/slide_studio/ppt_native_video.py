"""Offline video handling. Follow no external URI, even with local matching enabled."""
from __future__ import annotations
from contextlib import nullcontext
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote
from deck import check
import stat

MAX_VIDEO=256*1024**2
SUPPORTED=(".wmv",".avi",".mp4",".m4v",".webm")
SIGNATURE=b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c"


def clip_name(uri):
    # Only use the final file name. Never disclose the old workstation's path.
    if not isinstance(uri,str) or not uri.lower().startswith("file:") and ":" in uri and not (
            len(uri)>2 and uri[1]==":" and uri[2] in "/\\"):
        return None
    if uri.startswith(("//","\\\\")):return None
    part=unquote(uri.replace("\\","/").split("/")[-1])
    if (not part or len(part)>250 or not part.lower().endswith(SUPPORTED)
            or any(c in '/\\:*?"<>|' or ord(c)<32 for c in part) or part.startswith(".")
            or (hasattr(os.path,"isreserved") and os.path.isreserved(part))):return None
    return part


def local_clip(folder, name):
    if not folder or not name or name!=clip_name(name):return
    parent=Path(folder).resolve(strict=True)
    if str(parent).startswith("\\\\"):return
    path=parent/name
    if not path.is_file() or path.is_symlink() or path.resolve(strict=True).parent!=parent:return
    if getattr(path.stat(),"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:return
    with path.open("rb")as f:
        check(0<os.fstat(f.fileno()).st_size<=MAX_VIDEO,"视频超过 256 MiB")
        data=f.read(MAX_VIDEO+1)
    check(len(data)<=MAX_VIDEO,"视频过大")
    return data


def _clear_generated_dates(path):
    """Remove only the local encoder's clock from a newly transcoded MP4.

    Do not rewrite sample timestamps, offsets, track lengths, source MP4s or
    any embedded media streams. Malformed or unknown headers are left alone.
    """
    slots=[]
    with path.open("r+b") as file:
        def boxes(pos,end,level):
            while pos<end:
                if end-pos<8:return False
                file.seek(pos)
                size,kind=struct.unpack(">I4s",file.read(8))
                payload=pos+8
                if size==1:
                    if end-pos<16:return False
                    size=struct.unpack(">Q",file.read(8))[0]
                    payload+=8
                if not size:size=end-pos
                stop=pos+size
                if stop<payload or stop>end:return False
                if level<3 and kind==(b"moov",b"trak",b"mdia")[level]:
                    if not boxes(payload,stop,level+1):return False
                if level and kind==(b"mvhd",b"tkhd",b"mdhd")[level-1]:
                    if stop-payload<20:return False
                    version=file.read(1)
                    if version not in (b"\0",b"\1"):return False
                    slots.append((payload+4,8 if version==b"\0" else 16))
                    if len(slots)>512:return False
                pos=stop
            return True

        if boxes(0,os.fstat(file.fileno()).st_size,0):
            for at,length in slots:
                file.seek(at)
                file.write(b"\0"*length)


def mp4_codecs(data):
    """Read the sample entry types, never search the media payload for FourCCs."""
    # A hostile size or entry count must not lead to recursion, a large copy,
    # or a scan proportional to the number of samples in a movie.
    found=set()
    stack=[(0,len(data),0)]
    route=(b"moov",b"trak",b"mdia",b"minf",b"stbl",b"stsd")
    remaining=16384
    while stack:
        start,end,depth=stack.pop()
        entries=None
        if depth==len(route):
            if end-start<8:continue
            entries=struct.unpack_from(">I",data,start+4)[0]
            start+=8
        while start+8<=end and entries!=0:
            remaining-=1
            if remaining<0:return frozenset()
            size,kind=struct.unpack_from(">I4s",data,start)
            payload=start+8
            if size==1:
                if payload+8>end:break
                size=struct.unpack_from(">Q",data,payload)[0]
                payload+=8
            stop=start+size if size else end
            if stop<payload or stop>end:break
            if entries is not None:
                entries-=1
                found.add(kind)
            elif kind==route[depth]:
                stack.append((payload,stop,depth+1))
            start=stop
    return frozenset(found)


def movie(data,suffix,materials):
    mp4=suffix in (".mp4",".m4v") and data[4:8]==b"ftyp"
    # Edge can report a valid duration for an audio track while silently
    # skipping an MPEG-4 Part 2 video track in the same MP4.
    if mp4 and not mp4_codecs(data).intersection({b"mp4v",b"XVID",b"DIVX",b"s263"}):
        return "video/mp4",data
    if suffix==".webm" and data.startswith(b"\x1aE\xdf\xa3"):return "video/webm",data
    if not (mp4 or (suffix==".wmv" and data.startswith(SIGNATURE)) or
            (suffix==".avi" and data[:4]==b"RIFF" and data[8:12]==b"AVI ")):
        raise ValueError("视频编码不受支持")
    exe=Path(__file__).with_name("StudioVideo.exe")
    if not exe.is_file() and not (exe.parent.parent/"Keye.exe").is_file():
        exe=Path(sys.executable).parent.parent/"app/StudioVideo.exe"
    if os.name!="nt" or not exe.is_file():raise ValueError("未安装 Windows 媒体转换组件")
    slot = getattr(getattr(materials, "progress", None), "video_slot", nullcontext)
    with slot(), tempfile.TemporaryDirectory(dir=materials.root) as tmp:
        src=Path(tmp)/("source"+suffix)
        out=Path(tmp)/"movie.mp4"
        src.write_bytes(data)
        materials.check()
        # This is our own child, exclusively for this item. Never touch other media processes.
        with subprocess.Popen([str(exe),str(src),str(out)],executable=str(exe),stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))as proc:
            try:
                for attempt in range(3600):
                    materials.check()
                    try:proc.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        if out.exists() and out.stat().st_size>MAX_VIDEO:raise ValueError("视频转码后超过 256 MiB")
                        continue
                    break
                else:raise ValueError("本地视频转码超时")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        if proc.returncode!=0 or not out.exists() or not 0<out.stat().st_size<=MAX_VIDEO:
            raise ValueError("Windows 未能转码此视频")
        _clear_generated_dates(out)
        result=out.read_bytes()
        check(result[4:8]==b"ftyp" and mp4_codecs(result).intersection({b"avc1",b"avc3"}),
              "视频转码输出无有效的 H.264 画面")
        from ppt_native_mux import stable_playback_copy
        return "video/mp4",stable_playback_copy(result,materials.check)
