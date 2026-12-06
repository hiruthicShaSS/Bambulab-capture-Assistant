"""Unpacking uploads (zip / tar / single image) and streaming zip downloads."""
import io
import tarfile
import tempfile
import zipfile
from pathlib import Path

from .tracker import IMAGE_EXT, safe_name


def extract_images(src: Path, work: Path, fallback_name="upload.jpg"):
    """Returns [(name, path)] of images found in src (zip, tar, tar.gz or a bare image)."""
    work.mkdir(parents=True, exist_ok=True)
    out = []
    with open(src, "rb") as f:
        head = f.read(4)
        if not head.strip(b"\0"):
            f.seek(0)
            if not f.read(1 << 16).strip(b"\0"):
                return []  # empty tar: the phone had nothing new
    if head.startswith(b"PK"):
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                name = safe_name(info.filename)
                if info.is_dir() or Path(name).suffix.lower() not in IMAGE_EXT:
                    continue
                dest = work / name
                with z.open(info) as r, open(dest, "wb") as w:
                    while chunk := r.read(1 << 20):
                        w.write(chunk)
                out.append((name, dest))
    elif tarfile.is_tarfile(src):
        with tarfile.open(src) as t:
            for m in t.getmembers():
                name = safe_name(m.name)
                if not m.isfile() or Path(name).suffix.lower() not in IMAGE_EXT:
                    continue
                dest = work / name
                with t.extractfile(m) as r, open(dest, "wb") as w:
                    while chunk := r.read(1 << 20):
                        w.write(chunk)
                out.append((name, dest))
    elif head[:2] == b"\xff\xd8" or head == b"\x89PNG":
        name = safe_name(fallback_name)
        dest = work / name
        src.replace(dest)
        out.append((name, dest))
    else:
        raise ValueError("not a zip, tar or image")
    return out


class _Pipe(io.RawIOBase):
    def __init__(self):
        self.buf = bytearray()

    def writable(self):
        return True

    def write(self, b):
        self.buf += b
        return len(b)

    def take(self):
        data, self.buf = bytes(self.buf), bytearray()
        return data


def stream_zip(entries):
    """entries: [(arcname, path)]. Yields zip bytes without building the file on disk."""
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for arcname, path in entries:
            if isinstance(path, (bytes, str)) and not isinstance(path, Path):
                z.writestr(arcname, path)
            else:
                with open(path, "rb") as r, z.open(arcname, "w", force_zip64=True) as w:
                    while chunk := r.read(1 << 20):
                        w.write(chunk)
                        if len(pipe.buf) > (4 << 20):
                            yield pipe.take()
            yield pipe.take()
    yield pipe.take()


def temp_dir(base: Path):
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=base))
