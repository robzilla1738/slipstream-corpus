import hashlib
import json
import os
import random
import shutil
import socket
import string
import struct
import tempfile
import time
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = PROJECT_ROOT / "data"
STATE_ROOT = PROJECT_ROOT / "state"
REPORTS_ROOT = PROJECT_ROOT / "reports"
LOGS_ROOT = PROJECT_ROOT / "logs"


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def monotonic_ms() -> int:
    return int(time.monotonic() * 1000)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stable_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def stable_hash(obj) -> str:
    return sha256_bytes(stable_json(obj).encode("utf-8"))


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write_json_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    write_bytes_atomic(path, data.encode("utf-8"))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def append_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_jsonl(path: Path):
    path = Path(path)
    if path.suffix == ".gz":
        import gzip
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def content_address_blob(data: bytes, ext: str, root: Path = DATA_ROOT / "blobs") -> dict:
    digest = sha256_bytes(data)
    sub = root / digest[:2]
    path = sub / f"{digest}{ext}"
    if not path.exists():
        write_bytes_atomic(path, data)
    return {"sha256": digest, "path": str(path.relative_to(PROJECT_ROOT)), "bytes": len(data)}


def random_ref(rng: random.Random, n: int = 5) -> str:
    return "e" + "".join(rng.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def png_stats(path: Path) -> dict:
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"valid": False, "reason": "not_png", "bytes": len(data)}
    pos = 8
    width = height = None
    idat = bytearray()
    color_type = None
    bit_depth = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos+4])[0]
        ctype = data[pos+4:pos+8]
        payload = data[pos+8:pos+8+length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", payload[:10])
        elif ctype == b"IDAT":
            idat.extend(payload)
        elif ctype == b"IEND":
            break
    result = {"valid": width is not None, "width": width, "height": height, "bytes": len(data), "color_type": color_type, "bit_depth": bit_depth}
    # Detect trivially blank RGB/RGBA images when possible. Supports non-interlaced 8-bit RGB/RGBA.
    try:
        raw = zlib.decompress(bytes(idat))
        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
        if width and height and bit_depth == 8 and channels in (1, 3, 4):
            stride = width * channels
            vals = []
            offset = 0
            prev = bytearray(stride)
            # PNG filters are enough for a variance estimate; implement all filter types.
            for _y in range(height):
                filt = raw[offset]
                scan = bytearray(raw[offset+1:offset+1+stride])
                offset += 1 + stride
                bpp = channels
                if filt == 1:
                    for i in range(stride):
                        left = scan[i-bpp] if i >= bpp else 0
                        scan[i] = (scan[i] + left) & 255
                elif filt == 2:
                    for i in range(stride):
                        scan[i] = (scan[i] + prev[i]) & 255
                elif filt == 3:
                    for i in range(stride):
                        left = scan[i-bpp] if i >= bpp else 0
                        scan[i] = (scan[i] + ((left + prev[i]) // 2)) & 255
                elif filt == 4:
                    for i in range(stride):
                        a = scan[i-bpp] if i >= bpp else 0
                        b = prev[i]
                        c = prev[i-bpp] if i >= bpp else 0
                        p = a + b - c
                        pa, pb, pc = abs(p-a), abs(p-b), abs(p-c)
                        pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                        scan[i] = (scan[i] + pr) & 255
                vals.extend(scan[::max(1, stride // 512)])
                prev = scan
            if vals:
                mean = sum(vals) / len(vals)
                var = sum((v - mean) ** 2 for v in vals) / len(vals)
                result.update({"mean": round(mean, 3), "variance": round(var, 3), "blank": var < 0.5})
    except Exception as exc:
        result["decode_error"] = str(exc)
    return result


def image_stats(path: Path) -> dict:
    data = path.read_bytes()
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            width, height = img.size
            fmt = img.format
            gray = img.convert("L")
            stat = ImageStat.Stat(gray.resize((min(256, gray.width), min(256, gray.height))))
            return {
                "valid": True,
                "width": width,
                "height": height,
                "bytes": len(data),
                "format": fmt,
                "mean": round(stat.mean[0], 3),
                "variance": round(stat.var[0], 3),
                "blank": stat.var[0] < 0.5,
            }
    except Exception as exc:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return png_stats(path)
        return {"valid": False, "reason": str(exc), "bytes": len(data)}


def compress_image_bytes(data: bytes, max_width: int = 768, quality: int = 50) -> dict:
    """Normalize a screenshot for durable corpus storage as WebP.

    Coordinates in downstream observations must be expressed in the returned
    output pixel dimensions, not the original capture dimensions.
    """
    import io
    from PIL import Image
    with Image.open(io.BytesIO(data)) as img:
        rgb = img.convert("RGB")
        src_width, src_height = rgb.size
        if src_width > max_width:
            out_width = max_width
            out_height = max(1, round(src_height * out_width / src_width))
            rgb = rgb.resize((out_width, out_height), Image.Resampling.LANCZOS)
        else:
            out_width, out_height = src_width, src_height
        buf = io.BytesIO()
        rgb.save(buf, "WEBP", quality=quality, method=4)
        return {
            "data": buf.getvalue(),
            "width": out_width,
            "height": out_height,
            "source_width": src_width,
            "source_height": src_height,
            "scale": out_width / src_width,
            "format": "WEBP",
        }


def copytree_reset(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def host_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"
