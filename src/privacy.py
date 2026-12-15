import re
from pathlib import Path

from util import sha256_bytes

PATTERNS = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "bearer_token": re.compile(r"\b(?:bearer\s+)?[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b", re.I),
    "aws_key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "private_key": re.compile(r"BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "credit_card": re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
    "password_label": re.compile(r"\b(?:password|passwd|pwd)\s*[:=]", re.I),
}


def ocr_image(path: Path, max_results=500):
    import Vision
    import Quartz
    data = Path(path).read_bytes()
    src = Quartz.CGImageSourceCreateWithData(data, None)
    if src is None:
        return {"ok": False, "error": "image_source_unavailable", "items": []}
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if img is None:
        return {"ok": False, "error": "cgimage_unavailable", "items": []}
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(True)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, {})
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        return {"ok": False, "error": str(err), "items": []}
    items = []
    for obs in (req.results() or [])[:max_results]:
        candidates = obs.topCandidates_(1)
        if candidates:
            items.append({"text": candidates[0].string(), "confidence": float(candidates[0].confidence())})
    return {"ok": True, "items": items}


def luhn_valid(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def credit_card_matches(text):
    matches = []
    for match in PATTERNS["credit_card"].finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            matches.append(match.group(0))
    return matches


def scan_image_privacy(path: Path):
    ocr = ocr_image(path)
    if not ocr.get("ok"):
        return {"pass": False, "reason": "ocr_failed", "ocr_error": ocr.get("error"), "hit_types": ["ocr_failed"], "ocr_sha256": None, "ocr_item_count": 0}
    text = "\n".join(x["text"] for x in ocr["items"])
    hits = []
    for name, pattern in PATTERNS.items():
        if name == "credit_card":
            if credit_card_matches(text):
                hits.append(name)
        elif pattern.search(text):
            hits.append(name)
    return {
        "pass": not hits,
        "reason": "sensitive_pattern" if hits else "clean",
        "hit_types": hits,
        "ocr_sha256": sha256_bytes(text.encode("utf-8")),
        "ocr_item_count": len(ocr["items"]),
        "min_confidence": min((x["confidence"] for x in ocr["items"]), default=None),
    }
