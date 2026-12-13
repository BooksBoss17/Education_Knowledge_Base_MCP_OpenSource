"""Read-only image and MTEF input for the native importer. Never activate OLE."""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import uuid
from xml.etree import ElementTree as ET

PNG = b"\x89PNG\r\n\x1a\n"


def _child(module, args, data, timeout=15):
    proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name(module)), *args],
                          input=data, capture_output=True, timeout=timeout, executable=sys.executable,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError("嵌入对象无法解码")
    return proc.stdout


def equation(data, *, decoder=None):
    if len(data) > 8*1024**2 or not data:
        return None
    try:
        from ppt_native_math import verified
        text = (decoder or _child)("legacy_math.py", [], data).decode("utf8")
        return verified(text)
    except (ValueError, ET.ParseError, OSError, subprocess.SubprocessError):
        return None


def raster_size(width, height):
    scale=min(4,3840/max(width,height,1))
    return tuple(max(1,round(n*scale)) for n in (width,height))


def texture_size(data):
    """Get the physical tile size in slide points, using only a bounded header."""
    dx=dy=96
    w=h=0
    if data.startswith(PNG) and len(data)>=33:
        w,h=struct.unpack_from(">II",data,16)
        pos=33
        while pos+12<=len(data):
            n,kind=struct.unpack_from(">I4s",data,pos)
            if kind==b"IDAT" or pos+n+12>len(data):break
            if kind==b"pHYs" and n==9 and data[pos+16]==1:
                x,y=struct.unpack_from(">II",data,pos+8)
                dx,dy=x*.0254,y*.0254
                break
            pos+=12+n
    elif data.startswith(b"\xff\xd8"):
        pos=2
        while pos+4<=len(data) and data[pos]==255:
            marker=data[pos+1]
            n=struct.unpack_from(">H",data,pos+2)[0]
            if n<2 or pos+n+2>len(data) or marker==0xda:break
            if marker==0xe0 and n>=16 and data[pos+4:pos+9]==b"JFIF\0":
                unit,x,y=struct.unpack_from(">BHH",data,pos+11)
                if unit in (1,2):
                    scale=1 if unit==1 else 2.54
                    dx,dy=x*scale,y*scale
            if marker in (0xc0,0xc1,0xc2,0xc3) and n>=7:
                h,w=struct.unpack_from(">HH",data,pos+5)
                break
            pos+=2+n
    elif data.startswith((b"GIF87a",b"GIF89a")) and len(data)>=10:
        w,h=struct.unpack_from("<HH",data,6)
    if w and h:
        return [round(n*72/(dpi if 10<=dpi<=2400 else 96),4) for n,dpi in ((w,dx),(h,dy))]
    return None


def image(data, width, height, *, decoder=None):
    if not data or len(data)>256*1024**2:
        raise ValueError("图片过大或为空")
    if data.startswith(PNG) and len(data)>=33:
        return "image/png", data
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", data
    if data.startswith((b"GIF87a",b"GIF89a")):
        return "image/gif", data
    if data[:4]==b"RIFF" and data[8:12]==b"WEBP":
        return "image/webp", data
    # Bitmap records in OfficeArt often omit the 14-byte file header.
    if data[:4] in (b'(\x00\x00\x00',b'l\x00\x00\x00',b'|\x00\x00\x00') and len(data)>=40:
        size, w, h, planes, bits, kind = struct.unpack_from("<IiiHHI", data)
        if planes==1 and 0<w<=32768 and 0<abs(h)<=32768 and bits in (1,4,8,16,24,32):
            colors=struct.unpack_from("<I",data,32)[0] or ((1<<bits) if bits<=8 else 0)
            offset=14+size+colors*4+(12 if kind==3 and size==40 else 0)
            if offset<len(data)+14:
                data=struct.pack("<2sIII",b"BM",len(data)+14,0,offset)+data
    if data[:2] not in (b"II",b"MM",b"BM",b"\x01\x00",b"\x02\x00",b"\xd7\xcd"):
        raise ValueError("未识别的图像编码")
    size=list(map(str,raster_size(width,height)))
    try:
        result=(decoder or _child)("ppt_native_images.py",size,data)
    except (OSError,subprocess.SubprocessError) as error:
        raise ValueError("矢量或位图解码超时") from error
    if not result.startswith(PNG):
        raise ValueError("矢量或位图未能转换")
    return "image/png",result


def _windows_png(data,w,h):
    """Bounded GDI+ render in a short-lived, isolated process. No Office runtime."""
    import ctypes as c
    dll=c.WinDLL("gdiplus")
    ptr=c.c_void_p
    ref=c.byref
    class Init(c.Structure):
        _fields_=[("version",c.c_uint32),("debug",ptr),("no_thread",c.c_int),("no_external",c.c_int)]
    def gd(name,*args):
        status=getattr(dll,name)(*args)
        if status:
            raise ValueError(f"Cannot decode image ({name} {status})")
    token=ptr()
    gd("GdiplusStartup",ref(token),ref(Init(1,None,0,1)),None)
    mem=c.WinDLL("shlwapi").SHCreateMemStream
    mem.restype=ptr
    mem.argtypes=[c.c_char_p,c.c_uint]
    stream=ptr(mem(data,len(data)))
    original,bitmap,graphics=ptr(),ptr(),ptr()
    try:
        if not stream:raise MemoryError()
        gd("GdipLoadImageFromStream",stream,ref(original))
        iw,ih,kind=c.c_uint(),c.c_uint(),c.c_uint()
        gd("GdipGetImageWidth",original,ref(iw))
        gd("GdipGetImageHeight",original,ref(ih))
        gd("GdipGetImageType",original,ref(kind))
        if kind.value==1:
            w,h=iw.value,ih.value
        if not (0<w<=32768 and 0<h<=32768 and w*h<=32000000):
            raise ValueError("Invalid image dimensions")
        gd("GdipCreateBitmapFromScan0",w,h,0,0x26200A,None,ref(bitmap))
        gd("GdipGetImageGraphicsContext",bitmap,ref(graphics))
        gd("GdipGraphicsClear",graphics,0)
        gd("GdipSetSmoothingMode",graphics,4)
        gd("GdipSetInterpolationMode",graphics,7)
        gd("GdipDrawImageRectI",graphics,original,0,0,w,h)
        gd("GdipDeleteGraphics",graphics)
        graphics=ptr()
        encoder=c.create_string_buffer(uuid.UUID("557cf406-1a04-11d3-9a73-0000f81ef32e").bytes_le)
        with tempfile.TemporaryDirectory(prefix="keye-metafile-") as tmp:
            path=Path(tmp)/"image.png"
            gd("GdipSaveImageToFile",bitmap,c.c_wchar_p(str(path)),ref(encoder),None)
            return path.read_bytes()
    finally:
        if graphics:dll.GdipDeleteGraphics(graphics)
        if bitmap:dll.GdipDisposeImage(bitmap)
        if original:dll.GdipDisposeImage(original)
        if stream:
            table=c.cast(stream,c.POINTER(c.POINTER(ptr))).contents
            c.WINFUNCTYPE(c.c_ulong,ptr)(table[2])(stream)
        dll.GdiplusShutdown(token)


if __name__=="__main__":
    w,h=map(int,sys.argv[1:])
    data=sys.stdin.buffer.read(256*1024**2+1)
    if os.name=="nt":
        sys.stdout.buffer.write(_windows_png(data,w,h))
    else:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image_in:
            if image_in.width*image_in.height>32000000: raise ValueError("Image is too large")
            image_in.convert("RGBA").save(sys.stdout.buffer,"PNG")
