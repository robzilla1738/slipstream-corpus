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


def _fit_score(boxes, width, height, ox, oy, sx, sy):
    inside = 0
    total = 0
    for b in boxes:
        if not b or len(b) != 4:
            continue
        total += 1
        cx = ((b[0] - ox) * sx + (b[2] - ox) * sx) / 2
        cy = ((b[1] - oy) * sy + (b[3] - oy) * sy) / 2
        if 0 <= cx < width and 0 <= cy < height:
            inside += 1
    return (inside / total) if total else 0.0


def infer_box_transform(obs, width, height):
    """Infer (ox, oy, sx, sy) mapping raw control boxes into image pixels.

    Collectors have emitted boxes in different spaces over the corpus history:
    screen-absolute logical coordinates for window captures, stored-image
    pixels for most fullscreen captures, and source-resolution pixels for some
    paths. The correct transform places control centers inside the image;
    candidates are scored and the best fit wins, preferring the simpler
    transform on ties.
    """
    controls = obs.get("controls") or []
    boxes = [c.get("box") for c in controls if c.get("box")]
    if not boxes:
        return (0.0, 0.0, 1.0, 1.0)
    src = obs.get("source_size_px") or obs.get("size_px") or [width, height]
    sx = width / max(src[0], 1)
    sy = height / max(src[1], 1)
    bounds = obs.get("capture_window_bounds")
    origin = (float(bounds[0]), float(bounds[1])) if bounds and len(bounds) >= 2 else None
    candidates = []
    if origin:
        candidates.append((origin[0], origin[1], 1.0, 1.0))
        candidates.append((origin[0], origin[1], sx, sy))
    candidates.append((0.0, 0.0, 1.0, 1.0))
    if abs(sx - 1.0) > 0.01 or abs(sy - 1.0) > 0.01:
        candidates.append((0.0, 0.0, sx, sy))
    best, best_score = candidates[0], -1.0
    for cand in candidates:
        score = _fit_score(boxes, width, height, *cand)
        if score > best_score + 1e-9:
            best, best_score = cand, score
    return best


def normalize_control_boxes(obs, width=None, height=None):
    """Return copies of obs controls with boxes normalized to true image pixels.

    Returns None when there is nothing to normalize. width/height default to
    size_px because that is what the stored image reports; callers rendering
    the actual image should pass real pixel dimensions.
    """
    controls = obs.get("controls") or []
    if not controls:
        return []
    size = obs.get("size_px") or obs.get("source_size_px")
    if width is None or height is None:
        if not size:
            return [dict(c) for c in controls]
        width, height = size[0], size[1]
    ox, oy, sx, sy = infer_box_transform(obs, width, height)
    out = []
    for c in controls:
        nc = dict(c)
        b = c.get("box")
        if b and len(b) == 4:
            nb = list(b)
            for i in range(4):
                nb[i] = round((b[i] - (ox if i % 2 == 0 else oy)) * (sx if i % 2 == 0 else sy), 2)
            nc["box"] = nb
        out.append(nc)
    return out


def render_marks(image_bytes, controls, source_size, size_px, origin=None, transform=None, obs=None):
    """Return webp bytes of the frame with labelled ref chips overlaid.

    transform: explicit (ox, oy, sx, sy) mapping raw control boxes into image
    pixels. When obs is given the transform is inferred from box/image fit,
    which corrects historical coordinate-space inconsistencies. The origin/
    source_size arguments are the legacy fallback path.
    """
    from PIL import Image, ImageDraw
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    width, height = img.size
    if obs is not None:
        ox, oy, sx, sy = infer_box_transform(obs, width, height)
    elif transform is not None:
        ox, oy, sx, sy = transform
    else:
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
    conn.execute("CREATE TABLE IF NOT EXISTS marks_v2(src_sha TEXT PRIMARY KEY, marked_sha TEXT, marked_path TEXT)")
    return conn


def cache_lookup(src_sha):
    if not src_sha:
        return None
    try:
        conn = _cache_conn()
        row = conn.execute("SELECT marked_sha,marked_path FROM marks_v2 WHERE src_sha=?", (src_sha,)).fetchone()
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
        conn.execute("INSERT OR IGNORE INTO marks_v2(src_sha,marked_sha,marked_path) VALUES(?,?,?)", (src_sha, result["image_sha256"], result["image"]))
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
    data = render_marks(path.read_bytes(), controls, obs.get("source_size_px"), obs.get("size_px"), obs=obs)
    blob = content_address_blob(data, ".webp")
    result = {"image": blob["path"], "image_sha256": blob["sha256"], "marks": "set_of_refs.v2"}
    _MARK_CACHE[key] = result
    cache_store(obs.get("image_sha256"), result)
    return result
