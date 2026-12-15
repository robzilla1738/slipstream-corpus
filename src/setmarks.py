"""Set-of-marks rendering for vision training rows.

Screenshot-only rows must make every referenced control visible in the image,
otherwise the model is asked to predict random ref tokens it cannot see. This
renderer draws a labelled chip with the control's ref at each control's box so
the target action ref is literally readable in the pixels.
"""
import io

from util import content_address_blob

FONT_PATHS = [
    "/System/Library/Fonts/Monaco.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
]

PALETTE = [
    (255, 230, 0),    # yellow chip / black text
    (0, 229, 255),    # cyan
    (255, 153, 153),  # light red
    (170, 255, 170),  # light green
]


def _font(size):
    from PIL import ImageFont
    for path in FONT_PATHS:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def render_marks(image_bytes, controls, source_size, size_px, origin=None):
    """Return webp bytes of the frame with labelled ref chips overlaid.

    origin: optional (x, y) screen-space origin of the captured image. Native
    window captures store control boxes in screen-absolute coordinates while
    the image is window-relative, so the window origin must be subtracted.
    """
    from PIL import Image, ImageDraw
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    width, height = img.size
    src_w, src_h = (source_size or size_px or [width, height])[:2]
    sx = width / max(src_w, 1)
    sy = height / max(src_h, 1)
    ox, oy = (origin or (0, 0))
    font_size = max(12, int(round(width / 64)))
    font = _font(font_size)
    draw = ImageDraw.Draw(img, "RGBA")
    index = 0
    for control in controls or []:
        box = control.get("box")
        ref = control.get("ref")
        if not box or not ref or len(box) != 4:
            continue
        x0, y0, x1, y1 = [(v - (ox if i % 2 == 0 else oy)) * (sx if i % 2 == 0 else sy) for i, v in enumerate(box)]
        if x1 - x0 < 4 or y1 - y0 < 4:
            continue
        if x1 < 0 or y1 < 0 or x0 >= width or y0 >= height:
            continue
        chip, outline = PALETTE[index % len(PALETTE)], (200, 0, 0)
        draw.rectangle([x0, y0, x1, y1], outline=(255, 0, 0, 160), width=1)
        text = str(ref)
        tw = draw.textlength(text, font=font)
        th = font_size + 4
        tx = x0
        ty = y0 - th if y0 - th >= 0 else y0
        draw.rectangle([tx, ty, tx + tw + 6, ty + th], fill=chip + (235,), outline=(0, 0, 0, 220))
        draw.text((tx + 3, ty + 1), text, fill=(0, 0, 0), font=font)
        index += 1
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=55)
    return buf.getvalue()


_MARK_CACHE = {}


def _cache_conn():
    import sqlite3
    from util import PROJECT_ROOT
    path = PROJECT_ROOT / "state" / "setmarks.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20)
    conn.execute("CREATE TABLE IF NOT EXISTS marks(src_sha TEXT PRIMARY KEY, marked_sha TEXT, marked_path TEXT)")
    return conn


def cache_lookup(src_sha):
    if not src_sha:
        return None
    try:
        conn = _cache_conn()
        row = conn.execute("SELECT marked_sha,marked_path FROM marks WHERE src_sha=?", (src_sha,)).fetchone()
        conn.close()
        if row:
            return {"image": row[1], "image_sha256": row[0], "marks": "set_of_refs.v1"}
    except Exception:
        pass
    return None


def cache_store(src_sha, result):
    if not src_sha:
        return
    try:
        conn = _cache_conn()
        conn.execute("INSERT OR IGNORE INTO marks(src_sha,marked_sha,marked_path) VALUES(?,?,?)", (src_sha, result["image_sha256"], result["image"]))
        conn.commit(); conn.close()
    except Exception:
        pass


def marked_observation_image(obs):
    """Content-address a marked variant of the observation frame.

    Returns dict with image/image_sha256 keys, or None when marking is
    impossible (no image, no controls with boxes).
    """
    from util import PROJECT_ROOT
    rel = obs.get("image")
    if not rel:
        return None
    key = obs.get("image_sha256") or rel
    if key in _MARK_CACHE:
        return _MARK_CACHE[key]
    cached = cache_lookup(obs.get("image_sha256"))
    if cached:
        # cached entry stores blob path in image field already
        from util import PROJECT_ROOT as _pr
        if (_pr / cached["image"]).exists():
            _MARK_CACHE[key] = cached
            return cached
    path = PROJECT_ROOT / rel
    if not path.exists():
        return None
    controls = obs.get("controls") or []
    if not any(c.get("box") and c.get("ref") for c in controls):
        return None
    origin = None
    bounds = obs.get("capture_window_bounds")
    if bounds and len(bounds) >= 2:
        origin = (bounds[0], bounds[1])
    data = render_marks(path.read_bytes(), controls, obs.get("source_size_px"), obs.get("size_px"), origin=origin)
    blob = content_address_blob(data, ".webp")
    result = {"image": blob["path"], "image_sha256": blob["sha256"], "marks": "set_of_refs.v1"}
    _MARK_CACHE[key] = result
    cache_store(obs.get("image_sha256"), result)
    return result
