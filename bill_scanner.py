"""
PocketPulse Smart Bill Scanner & Itemized Expense Engine
--------------------------------------------------------
Works offline on Windows with ZERO external .exe installers when using RapidOCR:
    py -m pip install streamlit pandas pillow rapidocr onnxruntime pypdfium2

Engine priority (automatic cascade):
  1. Gemini Vision (optional, only when GEMINI_API_KEY is supplied)
  2. Digital PDF text extraction (pypdfium2, fallback pypdf)
  3. Scanned PDF page rendering -> OCR (pypdfium2 -> image OCR)
  4. Offline RapidOCR (pure Python pip install; v3.x & legacy v1.x supported)
  5. Tesseract OCR fallback (auto-checks Windows default install paths)
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import time
import shutil
import sqlite3
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image, ImageFilter, ImageOps
except ImportError:
    Image = None  # type: ignore


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

CATEGORIES = [
    "Groceries",
    "Food & Dining",
    "Medical",
    "Transport",
    "Utilities",
    "Shopping",
    "Education",
    "Entertainment",
    "Other",
]


@dataclass
class BillItem:
    item_name: str
    qty: float = 1.0
    unit_price: float = 0.0
    line_total: float = 0.0
    raw_line: str = ""
    check: str = "ok"  # "ok" | "fixed" (auto-corrected) | "check" (qty x rate != amount)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ParsedBill:
    merchant_name: str = "Unknown Merchant"
    bill_date: str = ""
    category: str = "Other"
    subtotal: float = 0.0
    tax_amount: float = 0.0
    discount_amount: float = 0.0
    round_off: float = 0.0
    total_amount: float = 0.0
    items: List[BillItem] = field(default_factory=list)
    items_sum: float = 0.0
    reconciliation_status: str = "unknown"  # "exact" | "close" | "mismatch" | "no_items"
    reconciliation_diff: float = 0.0
    reconciliation_note: str = ""
    total_detected: bool = False  # True only when a real "Total / Net amount" line was read from the bill

    def refresh_totals(self) -> None:
        self.items_sum = round(sum(float(i.line_total or 0.0) for i in self.items), 2)
        if not self.bill_date:
            self.bill_date = date.today().isoformat()
        if self.subtotal <= 0 and self.items_sum > 0:
            self.subtotal = self.items_sum
        if self.total_amount <= 0 and self.items_sum > 0:
            self.total_amount = round(
                max(0.0, self.items_sum + self.tax_amount - self.discount_amount + self.round_off),
                2,
            )

        if not self.items:
            self.reconciliation_status = "no_items"
            self.reconciliation_diff = round(self.total_amount, 2)
            self.reconciliation_note = "No individual line items were detected."
            return

        if not self.total_detected:
            self.reconciliation_status = "unverified"
            self.reconciliation_diff = 0.0
            self.reconciliation_note = (
                "No bill total could be read, so item prices can't be verified — "
                "type the Bill Total from your bill to check them."
            )
            return

        # Compare both GST-inclusive (items_sum vs total) and GST-exclusive
        diff_inclusive = round(self.total_amount - self.items_sum, 2)
        expected_excl = round(
            self.items_sum + self.tax_amount - self.discount_amount + self.round_off, 2
        )
        diff_exclusive = round(self.total_amount - expected_excl, 2)

        best_diff = (
            diff_exclusive
            if abs(diff_exclusive) <= abs(diff_inclusive)
            else diff_inclusive
        )
        self.reconciliation_diff = best_diff

        if abs(best_diff) <= 0.50:
            self.reconciliation_status = "exact"
            self.reconciliation_note = "Items match the bill total."
        elif abs(best_diff) <= 2.50:
            self.reconciliation_status = "close"
            self.reconciliation_note = f"Close match (difference ₹{best_diff:+.2f}, likely rounding)."
        else:
            self.reconciliation_status = "mismatch"
            if best_diff > 0:
                self.reconciliation_note = (
                    f"Bill total is ₹{best_diff:.2f} higher than scanned items — "
                    "check if a line, tax, or charge was missed."
                )
            else:
                self.reconciliation_note = (
                    f"Scanned items exceed bill total by ₹{abs(best_diff):.2f} — "
                    "check discounts or duplicate lines."
                )


@dataclass
class ScanResult:
    engine: str
    raw_text: str
    lines: List[str]
    parsed: ParsedBill
    warnings: List[str] = field(default_factory=list)
    preview_png: Optional[bytes] = None
    avg_confidence: Optional[float] = None
    scan_seconds: Optional[float] = None


# ---------------------------------------------------------------------------
# Engine availability diagnostics
# ---------------------------------------------------------------------------

def find_tesseract_cmd() -> Optional[str]:
    """Locate tesseract.exe on PATH or standard Windows install locations."""
    found = shutil.which("tesseract")
    if found:
        return found
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        candidates.append(os.path.join(local_app, "Programs", "Tesseract-OCR", "tesseract.exe"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _has_rapidocr() -> Tuple[bool, str]:
    try:
        import rapidocr  # noqa: F401
        return True, "rapidocr (v3+)"
    except Exception:
        pass
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True, "rapidocr-onnxruntime (v1)"
    except Exception:
        return False, ""


def detect_available_engines() -> Dict[str, bool]:
    rapid_ok, _ = _has_rapidocr()
    try:
        import pypdfium2  # noqa: F401
        pdfium_ok = True
    except Exception:
        pdfium_ok = False
    try:
        import pypdf  # noqa: F401
        pypdf_ok = True
    except Exception:
        pypdf_ok = False
    try:
        import pytesseract  # noqa: F401
        tess_ok = find_tesseract_cmd() is not None
    except Exception:
        tess_ok = False
    try:
        from google import genai  # noqa: F401
        genai_ok = True
    except Exception:
        genai_ok = False

    return {
        "rapidocr": rapid_ok,
        "pdf_digital": pdfium_ok or pypdf_ok,
        "pdf_render": pdfium_ok,
        "tesseract": tess_ok,
        "gemini_sdk": genai_ok,
    }


# ---------------------------------------------------------------------------
# Image preprocessing & bounding-box row reconstruction
# ---------------------------------------------------------------------------

def preprocess_image(image_bytes: bytes, enhance: bool = False) -> Tuple[Any, bytes]:
    """EXIF-orient, resize sensibly, and optionally enhance thermal receipts."""
    if Image is None:
        raise RuntimeError("Pillow is not installed. Run: py -m pip install pillow")
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")

    w, h = img.size
    max_dim = max(w, h)
    if max_dim < 1000 and max_dim > 0:
        scale = min(2.5, 1300.0 / max_dim)
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    elif max_dim > 2200:
        scale = 2200.0 / max_dim
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)

    if enhance:
        gray = ImageOps.grayscale(img)
        gray = ImageOps.autocontrast(gray, cutoff=1)
        gray = gray.filter(ImageFilter.UnsharpMask(radius=1.4, percent=140, threshold=3))
        img = gray.convert("RGB")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return img, buf.getvalue()


def _box_metrics(box: Any) -> Tuple[float, float, float, float, float, float]:
    """Return (x_left, x_right, y_top, y_bottom, y_center, height) for a polygon box."""
    pts = _poly_points(box)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x_left, x_right = min(xs), max(xs)
    y_top, y_bottom = min(ys), max(ys)
    height = max(1.0, y_bottom - y_top)
    return x_left, x_right, y_top, y_bottom, 0.5 * (y_top + y_bottom), height


def _poly_points(box: Any) -> List[Tuple[float, float]]:
    pts = list(box)
    if pts and hasattr(pts[0], "tolist"):
        pts = [p.tolist() for p in pts]
    return [(float(p[0]), float(p[1])) for p in pts]


def _text_height(box: Any) -> float:
    """True text height of a (possibly tilted) box = its short side, not the padded bounding box."""
    pts = _poly_points(box)
    if len(pts) >= 4:
        w = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
        h = math.hypot(pts[3][0] - pts[0][0], pts[3][1] - pts[0][1])
        short = min(w, h)
        if short >= 4:
            return short
    return _box_metrics(box)[5]


def estimate_skew_degrees(detections: Sequence[Tuple[Any, str, float]]) -> float:
    """Median tilt of the text lines (degrees, image coords: positive = right side lower)."""
    angles: List[float] = []
    for box, _txt, _sc in detections:
        try:
            pts = _poly_points(box)
        except Exception:
            continue
        if len(pts) < 4:
            continue
        w = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
        h = math.hypot(pts[3][0] - pts[0][0], pts[3][1] - pts[0][1])
        if w < 40 or w < 2.5 * max(h, 1.0):
            continue
        angles.append(math.degrees(math.atan2(pts[1][1] - pts[0][1], pts[1][0] - pts[0][0])))
    if len(angles) < 4:
        return 0.0
    med = statistics.median(angles)
    return med if abs(med) <= 15.0 else 0.0


def deskew_detections(
    detections: Sequence[Tuple[Any, str, float]],
) -> List[Tuple[Any, str, float]]:
    """Rotate box coordinates so slightly tilted receipt photos get straight rows."""
    ang = estimate_skew_degrees(detections)
    if abs(ang) < 0.3:
        return list(detections)
    th = math.radians(ang)
    c, s = math.cos(th), math.sin(th)
    out: List[Tuple[Any, str, float]] = []
    for box, txt, sc in detections:
        pts = [(x * c + y * s, -x * s + y * c) for x, y in _poly_points(box)]
        out.append((pts, txt, sc))
    return out


def boxes_to_lines(
    detections: Sequence[Tuple[Any, str, float]],
    min_score: float = 0.25,
    deskew: bool = True,
) -> Tuple[List[str], Optional[float]]:
    """
    Reconstruct visual receipt rows from OCR bounding boxes.

    1. Straighten tilted photos (deskew) so a price on the right stays on the same row as its name.
    2. Group boxes into rows using the TRUE text height (not the padded detector box).
    3. Join boxes left-to-right, using a double space to preserve column gaps.
    """
    dets = []
    scores = []
    for box, text, score in detections:
        txt = (text or "").strip()
        if not txt:
            continue
        sc = float(score) if score is not None else 1.0
        if sc < min_score:
            continue
        dets.append((box, txt, sc))
        scores.append(sc)
    if not dets:
        return [], None

    if deskew:
        dets = deskew_detections(dets)

    items = []
    for box, txt, sc in dets:
        try:
            x_l, x_r, y_t, y_b, y_c, _h = _box_metrics(box)
            th = _text_height(box)
        except Exception:
            continue
        items.append((x_l, x_r, y_t, y_b, y_c, th, txt, sc))
    if not items:
        return [], None

    med_h = statistics.median([it[5] for it in items])
    items.sort(key=lambda it: (it[4], it[0]))

    rows: List[Dict[str, Any]] = []
    for it in items:
        x_l, x_r, y_t, y_b, y_c, h, txt, sc = it
        tol = max(5.0, 0.55 * min(med_h, max(h, 0.6 * med_h)))
        best_row = None
        best_dist = float("inf")
        for row in rows[-5:]:
            dist = abs(y_c - row["y_center"])
            if dist <= tol and dist < best_dist:
                best_dist, best_row = dist, row
        if best_row is not None:
            best_row["items"].append(it)
            ys = [x[4] for x in best_row["items"]]
            best_row["y_center"] = sum(ys) / len(ys)
        else:
            rows.append({"y_center": y_c, "items": [it]})

    rows.sort(key=lambda r: r["y_center"])
    lines: List[str] = []
    for row in rows:
        row_items = sorted(row["items"], key=lambda it: it[0])
        parts: List[str] = [row_items[0][6]]
        prev_xr = row_items[0][1]
        for cur in row_items[1:]:
            gap = cur[0] - prev_xr
            sep = "  " if gap > max(6.0, 0.45 * med_h) else " "
            parts.append(sep + cur[6])
            prev_xr = max(prev_xr, cur[1])
        line = "".join(parts).strip()
        if line:
            lines.append(line)

    avg_conf = round(sum(scores) / len(scores), 3) if scores else None
    return lines, avg_conf


# ---------------------------------------------------------------------------
# OCR backend runners
# ---------------------------------------------------------------------------

_RAPID_INSTANCE = None
_RAPID_MODE = ""


def _get_rapidocr_engine():
    global _RAPID_INSTANCE, _RAPID_MODE
    if _RAPID_INSTANCE is not None:
        return _RAPID_INSTANCE, _RAPID_MODE

    try:
        from rapidocr import RapidOCR
        _RAPID_INSTANCE = RapidOCR()
        _RAPID_MODE = "v3"
        return _RAPID_INSTANCE, _RAPID_MODE
    except Exception:
        pass

    from rapidocr_onnxruntime import RapidOCR
    _RAPID_INSTANCE = RapidOCR()
    _RAPID_MODE = "v1"
    return _RAPID_INSTANCE, _RAPID_MODE


def _rapid_detect(arr_bgr: Any) -> List[Tuple[Any, str, float]]:
    """Run RapidOCR on a BGR numpy image and return raw (box, text, score) detections."""
    engine, mode = _get_rapidocr_engine()
    dets: List[Tuple[Any, str, float]] = []
    if mode == "v3":
        result = engine(arr_bgr)
        boxes = getattr(result, "boxes", None)
        txts = getattr(result, "txts", None)
        scores = getattr(result, "scores", None)
        if boxes is not None and txts is not None:
            sc_list = list(scores) if scores is not None else [1.0] * len(txts)
            for box, txt, sc in zip(boxes, txts, sc_list):
                dets.append((box, str(txt), float(sc)))
    else:
        res, _ = engine(arr_bgr)
        if res:
            for row in res:
                if len(row) >= 3:
                    dets.append((row[0], str(row[1]), float(row[2])))
                elif len(row) == 2:
                    dets.append((row[0], str(row[1]), 1.0))
    return dets


def _run_rapidocr_bytes(png_bytes: bytes) -> Tuple[List[str], Optional[float]]:
    import numpy as np

    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    arr = np.ascontiguousarray(np.asarray(img)[:, :, ::-1])
    return boxes_to_lines(_rapid_detect(arr))


def _dedupe_detections(dets: List[Tuple[Any, str, float]]) -> List[Tuple[Any, str, float]]:
    """Drop duplicate boxes produced where two overlapping tiles both saw the same text."""
    ordered = sorted(dets, key=lambda d: -d[2])
    kept: List[Tuple[Any, str, float]] = []
    kept_boxes: List[Tuple[float, float, float, float]] = []
    for box, txt, sc in ordered:
        x_l, x_r, y_t, y_b, _yc, _h = _box_metrics(box)
        dup = False
        for (kx_l, kx_r, ky_t, ky_b) in kept_boxes:
            ix = min(x_r, kx_r) - max(x_l, kx_l)
            iy = min(y_b, ky_b) - max(y_t, ky_t)
            if ix <= 0 or iy <= 0:
                continue
            inter = ix * iy
            union = (x_r - x_l) * (y_b - y_t) + (kx_r - kx_l) * (ky_b - ky_t) - inter
            if union > 0 and inter / union > 0.45:
                dup = True
                break
        if not dup:
            kept.append((box, txt, sc))
            kept_boxes.append((x_l, x_r, y_t, y_b))
    return kept


def _enhance_pil(img: Any) -> Any:
    gray = ImageOps.grayscale(img)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    gray = gray.filter(ImageFilter.UnsharpMask(radius=1.6, percent=160, threshold=3))
    return gray.convert("RGB")


def _ocr_scaled_tiles(
    img: Any,
    scale: float,
    tile_h: int = 1600,
    overlap: int = 200,
    enhance: bool = False,
) -> List[Tuple[Any, str, float]]:
    """Upscale the photo, slice tall photos into overlapping strips, OCR each strip, merge detections."""
    import numpy as np

    w, h = img.size
    sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
    big = img if abs(scale - 1.0) < 1e-6 else img.resize((sw, sh), Image.Resampling.LANCZOS)
    if enhance:
        big = _enhance_pil(big)
    arr = np.ascontiguousarray(np.asarray(big.convert("RGB"))[:, :, ::-1])

    if sh <= tile_h * 1.25:
        spans = [(0, sh)]
    else:
        spans = []
        y = 0
        while True:
            y1 = min(sh, y + tile_h)
            spans.append((y, y1))
            if y1 >= sh:
                break
            y = y1 - overlap

    dets: List[Tuple[Any, str, float]] = []
    for y0, y1 in spans:
        crop = np.ascontiguousarray(arr[y0:y1])
        for box, txt, sc in _rapid_detect(crop):
            pts = [(x, yy + y0) for x, yy in _poly_points(box)]
            dets.append((pts, txt, sc))
    return _dedupe_detections(dets) if len(spans) > 1 else dets


def _run_tesseract_bytes(png_bytes: bytes) -> Tuple[List[str], Optional[float]]:
    import pytesseract
    from pytesseract import Output

    cmd = find_tesseract_cmd()
    if not cmd:
        raise RuntimeError("Tesseract executable not found.")
    pytesseract.pytesseract.tesseract_cmd = cmd
    img = Image.open(io.BytesIO(png_bytes))
    data = pytesseract.image_to_data(img, output_type=Output.DICT, config="--oem 3 --psm 6")

    n = len(data.get("text", []))
    detections: List[Tuple[Any, str, float]] = []
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        try:
            conf = float(data["conf"][i])
        except Exception:
            conf = -1.0
        if conf < 20:
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        box = [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]
        detections.append((box, txt, conf / 100.0))

    if detections:
        return boxes_to_lines(detections, min_score=0.2, deskew=False)
    raw = pytesseract.image_to_string(img, config="--oem 3 --psm 6")
    return [ln.strip() for ln in raw.splitlines() if ln.strip()], None


def _load_oriented_rgb(image_bytes: bytes) -> Any:
    img = Image.open(io.BytesIO(image_bytes))
    return ImageOps.exif_transpose(img).convert("RGB")


def _run_image_ocr(
    image_bytes: bytes,
    deep_scan: bool = False,
) -> Tuple[str, List[str], Optional[float], bytes, List[str]]:
    """
    Offline OCR with automatic self-checking.

    Fast mode (default): runs 1 resized pass (~1600px max edge) for speed; only runs
    a targeted tiled rescue pass if 0 items were found, confidence < 0.70, or a very
    tall receipt returned fewer than 3 items.
    Deep mode: runs all 3 passes (normal -> upscaled & tiled -> tiled & contrast-enhanced).
    """
    warnings: List[str] = []
    _, preview_png = preprocess_image(image_bytes, enhance=False)

    rapid_ok, _ = _has_rapidocr()
    if rapid_ok:
        try:
            img = _load_oriented_rgb(image_bytes)
            w, h = img.size
            max_dim = max(w, h)
            if deep_scan:
                if max_dim < 1000:
                    base_scale = min(2.5, 1300.0 / max_dim)
                elif max_dim > 2200:
                    base_scale = 2200.0 / max_dim
                else:
                    base_scale = 1.0
                tiled_scale = max(1.5, min(3.0, 2000.0 / max(w, 1)))
                passes = [
                    ("rapidocr (deep)", lambda: _ocr_scaled_tiles(img, base_scale, tile_h=10**9)),
                    ("rapidocr (tiled x%.1f)" % tiled_scale,
                     lambda: _ocr_scaled_tiles(img, tiled_scale)),
                    ("rapidocr (tiled, enhanced)",
                     lambda: _ocr_scaled_tiles(img, tiled_scale, enhance=True)),
                ]
                best: Optional[Tuple[float, str, List[str], Optional[float]]] = None
                for label, runner in passes:
                    dets = runner()
                    lines, conf = boxes_to_lines(dets)
                    parsed = parse_receipt_text("\n".join(lines))
                    sc = score_parse(parsed, len(lines))
                    if best is None or sc > best[0] + 1e-9:
                        best = (sc, label, lines, conf)
                    if parse_is_excellent(parsed):
                        break
                assert best is not None
                return best[1], best[2], best[3], preview_png, warnings
            else:
                if max_dim < 900:
                    fast_scale = min(2.0, 1200.0 / max_dim)
                elif max_dim > 1600:
                    fast_scale = 1600.0 / max_dim
                else:
                    fast_scale = 1.0

                dets = _ocr_scaled_tiles(img, fast_scale, tile_h=10**9)
                lines, conf = boxes_to_lines(dets)
                parsed = parse_receipt_text("\n".join(lines))
                best_sc = score_parse(parsed, len(lines))
                best_label, best_lines, best_conf = "rapidocr (fast)", lines, conf

                is_tall = (h / max(w, 1)) > 2.2
                needs_rescue = (
                    len(parsed.items) == 0
                    or (conf is not None and conf < 0.70)
                    or (is_tall and len(parsed.items) < 3)
                )
                if needs_rescue:
                    rescue_scale = max(1.2, min(2.2, 1600.0 / max(w, 1)))
                    dets2 = _ocr_scaled_tiles(img, rescue_scale)
                    lines2, conf2 = boxes_to_lines(dets2)
                    parsed2 = parse_receipt_text("\n".join(lines2))
                    sc2 = score_parse(parsed2, len(lines2))
                    if sc2 > best_sc + 1e-9:
                        best_label, best_lines, best_conf = "rapidocr (fast+tiled)", lines2, conf2

                return best_label, best_lines, best_conf, preview_png, warnings
        except Exception as exc:
            warnings.append(f"RapidOCR failed ({exc}); trying Tesseract fallback.")

    _, enhanced_png = preprocess_image(image_bytes, enhance=True)
    try:
        lines_t, conf_t = _run_tesseract_bytes(enhanced_png)
        return "tesseract", lines_t, conf_t, preview_png, warnings
    except Exception as exc:
        warnings.append(f"Tesseract unavailable ({exc}).")

    raise RuntimeError(
        "No working offline OCR engine found. Install RapidOCR (no .exe needed) with:\n"
        "py -m pip install rapidocr onnxruntime pillow pypdfium2"
    )


def _extract_pdf_digital_text(pdf_bytes: bytes) -> Tuple[str, Optional[bytes]]:
    """Extract embedded digital text from PDF, plus preview PNG of page 1 if available."""
    preview_png: Optional[bytes] = None
    text_parts: List[str] = []

    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(pdf_bytes)
        for idx in range(min(len(doc), 5)):
            page = doc[idx]
            if idx == 0:
                bitmap = page.render(scale=1.6)
                buf = io.BytesIO()
                bitmap.to_pil().save(buf, format="PNG")
                preview_png = buf.getvalue()
            tp = page.get_textpage()
            txt = tp.get_text_bounded() or ""
            if txt.strip():
                text_parts.append(txt.strip())
        combined = "\n".join(text_parts).strip()
        if combined:
            return combined, preview_png
    except Exception:
        pass

    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages[:5]:
            txt = page.extract_text() or ""
            if txt.strip():
                text_parts.append(txt.strip())
        return "\n".join(text_parts).strip(), preview_png
    except Exception:
        return "", preview_png


def _render_pdf_pages(pdf_bytes: bytes, max_pages: int = 3, dpi: int = 200) -> List[bytes]:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(pdf_bytes)
    scale = dpi / 72.0
    pages_png: List[bytes] = []
    for idx in range(min(len(doc), max_pages)):
        pil = doc[idx].render(scale=scale).to_pil()
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        pages_png.append(buf.getvalue())
    return pages_png


def _run_gemini_vision(
    file_bytes: bytes,
    mime_type: str,
    api_key: str,
    model_name: str = "gemini-3.8-flash",
) -> Tuple[ParsedBill, str]:
    """Optional cloud extraction using Gemini Vision for crumpled/handwritten bills."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        "Extract all details from this bill/receipt accurately. "
        "Return ONLY valid JSON matching this schema:\n"
        "{\n"
        '  "merchant_name": "store/restaurant name",\n'
        '  "bill_date": "YYYY-MM-DD (or empty string if absent)",\n'
        '  "category": "one of: Groceries, Food & Dining, Medical, Transport, Utilities, Shopping, Education, Entertainment, Other",\n'
        '  "subtotal": 0.0,\n'
        '  "tax_amount": 0.0,\n'
        '  "discount_amount": 0.0,\n'
        '  "round_off": 0.0,\n'
        '  "total_amount": 0.0,\n'
        '  "items": [{"item_name": "string", "qty": 1.0, "unit_price": 0.0, "line_total": 0.0}],\n'
        '  "raw_text": "exact line-by-line transcription of the receipt"\n'
        "}\n"
        "Rules: Include every purchased item (and delivery/packing fee if billed). "
        "Do NOT put GST/CGST/SGST/subtotal/grand total/cash/UPI/change inside items. "
        "Sum CGST + SGST + IGST into tax_amount. Use numeric floats only."
    )

    response = client.models.generate_content(
        model=model_name,
        contents=[
            types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
            prompt,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.0,
        ),
    )

    data = json.loads(response.text)
    cat = data.get("category", "Other")
    if cat not in CATEGORIES:
        cat = infer_category(data.get("merchant_name", ""), data.get("raw_text", ""))

    items: List[BillItem] = []
    for raw_it in data.get("items", []):
        name = str(raw_it.get("item_name", "")).strip()
        if not name:
            continue
        qty = float(raw_it.get("qty") or 1.0)
        line_total = float(raw_it.get("line_total") or 0.0)
        unit_price = float(raw_it.get("unit_price") or (line_total / qty if qty else line_total))
        items.append(
            BillItem(
                item_name=name,
                qty=round(qty, 3),
                unit_price=round(unit_price, 2),
                line_total=round(line_total, 2),
                raw_line=f"{name} | {qty:g} x {unit_price:.2f} = {line_total:.2f}",
            )
        )

    parsed = ParsedBill(
        merchant_name=str(data.get("merchant_name") or "Unknown Merchant").strip(),
        bill_date=normalize_date_str(str(data.get("bill_date") or "")) or date.today().isoformat(),
        category=cat,
        subtotal=round(float(data.get("subtotal") or 0.0), 2),
        tax_amount=round(float(data.get("tax_amount") or 0.0), 2),
        discount_amount=round(float(data.get("discount_amount") or 0.0), 2),
        round_off=round(float(data.get("round_off") or 0.0), 2),
        total_amount=round(float(data.get("total_amount") or 0.0), 2),
        items=items,
    )
    parsed.refresh_totals()
    return parsed, str(data.get("raw_text") or "")


# ---------------------------------------------------------------------------
# Public scan entrypoints
# ---------------------------------------------------------------------------

def scan_bill_bytes(
    file_bytes: bytes,
    filename: str = "bill.png",
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.8-flash",
    prefer_gemini: bool = False,
    deep_scan: bool = False,
) -> ScanResult:
    """Scan an uploaded bill image or PDF and return text + parsed itemized bill."""
    t0 = time.perf_counter()
    ext = Path(filename).suffix.lower()
    is_pdf = ext == ".pdf" or file_bytes[:4] == b"%PDF"
    mime_map = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".pdf": "application/pdf",
    }
    mime_type = mime_map.get(ext, "application/pdf" if is_pdf else "image/png")
    warnings: List[str] = []
    preview_png: Optional[bytes] = None

    # Generate preview PNG upfront for images
    if not is_pdf and Image is not None:
        try:
            _, preview_png = preprocess_image(file_bytes, enhance=False)
        except Exception:
            preview_png = None

    # 1. Optional Gemini Vision (best for crumpled/handwritten/angled photos)
    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if prefer_gemini and api_key:
        try:
            if is_pdf and preview_png is None:
                try:
                    pages = _render_pdf_pages(file_bytes, max_pages=1, dpi=140)
                    preview_png = pages[0] if pages else None
                except Exception:
                    pass
            parsed, raw_text = _run_gemini_vision(file_bytes, mime_type, api_key, gemini_model)
            lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            return ScanResult(
                engine=f"gemini ({gemini_model})",
                raw_text=raw_text,
                lines=lines,
                parsed=parsed,
                warnings=warnings,
                preview_png=preview_png,
                avg_confidence=None,
                scan_seconds=round(time.perf_counter() - t0, 2),
            )
        except Exception as exc:
            warnings.append(f"Gemini Vision failed ({exc}); fell back to offline OCR.")

    # 2. PDF digital text -> scanned PDF OCR fallback
    if is_pdf:
        digital_text, pdf_preview = _extract_pdf_digital_text(file_bytes)
        if pdf_preview is not None:
            preview_png = pdf_preview
        if len(re.sub(r"\s+", "", digital_text)) >= 40:
            lines = [ln.strip() for ln in digital_text.splitlines() if ln.strip()]
            parsed = parse_receipt_text(digital_text)
            return ScanResult(
                engine="pdf-text",
                raw_text=digital_text,
                lines=lines,
                parsed=parsed,
                warnings=warnings,
                preview_png=preview_png,
                scan_seconds=round(time.perf_counter() - t0, 2),
            )

        # Render scanned PDF pages and run offline OCR (fast defaults; deep_scan for full 3-page 200 DPI)
        try:
            pdf_max_pages = 3 if deep_scan else 2
            pdf_dpi = 200 if deep_scan else 150
            page_pngs = _render_pdf_pages(file_bytes, max_pages=pdf_max_pages, dpi=pdf_dpi)
        except Exception as exc:
            raise RuntimeError(
                f"PDF has no selectable text and rendering failed ({exc}). "
                "Install pypdfium2: py -m pip install pypdfium2"
            )
        all_lines: List[str] = []
        confs: List[float] = []
        used_engine = "pdf-ocr"
        for i, p_png in enumerate(page_pngs):
            if i == 0 and preview_png is None:
                preview_png = p_png
            eng, p_lines, p_conf, _, p_warns = _run_image_ocr(p_png, deep_scan=deep_scan)
            used_engine = f"pdf+{eng}"
            warnings.extend(p_warns)
            all_lines.extend(p_lines)
            if p_conf is not None:
                confs.append(p_conf)
        raw_text = "\n".join(all_lines)
        parsed = parse_receipt_text(raw_text)
        return ScanResult(
            engine=used_engine,
            raw_text=raw_text,
            lines=all_lines,
            parsed=parsed,
            warnings=warnings,
            preview_png=preview_png,
            avg_confidence=round(sum(confs) / len(confs), 3) if confs else None,
            scan_seconds=round(time.perf_counter() - t0, 2),
        )

    # 3. Image offline OCR (RapidOCR -> Tesseract fallback)
    eng, lines, conf, prev_png, ocr_warns = _run_image_ocr(file_bytes, deep_scan=deep_scan)
    warnings.extend(ocr_warns)
    raw_text = "\n".join(lines)
    parsed = parse_receipt_text(raw_text)
    if not parsed.items:
        warnings.append(
            "OCR detected text, but no clear item+price rows matched automatically. "
            "Check 'Raw Detected Text' or add items in the table below."
        )
    return ScanResult(
        engine=eng,
        raw_text=raw_text,
        lines=lines,
        parsed=parsed,
        warnings=warnings,
        preview_png=prev_png,
        avg_confidence=conf,
        scan_seconds=round(time.perf_counter() - t0, 2),
    )


def scan_raw_text(raw_text: str) -> ScanResult:
    lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    parsed = parse_receipt_text("\n".join(lines))
    return ScanResult(
        engine="manual-text",
        raw_text="\n".join(lines),
        lines=lines,
        parsed=parsed,
    )


# ---------------------------------------------------------------------------
# Indian GST / thermal receipt text parser
# ---------------------------------------------------------------------------

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# Patterns that should NEVER become line items
_SKIP_HEADER_WORDS = re.compile(
    r"^(tax\s*invoice|retail\s*invoice|cash\s*memo|credit\s*memo|estimate|bill\s*of\s*supply|"
    r"invoice|receipt|welcome\s+to|original\s+for|duplicate\s+for|customer\s+copy|store\s+copy|"
    r"duplicate\s+bill|cash\s*bill|memo)$",
    re.I,
)

_METADATA_RE = re.compile(
    r"(\bgstin\b|\bgst\s*no\b|\bfssai\b|\bcin\s*:|\bpan\s*no\b|\bpan\s*:|"
    r"\binvoice\s*(?:no|#|id)\b|\bbill\s*(?:no|#|id)\b|\breceipt\s*(?:no|#)\b|"
    r"\border\s*(?:no|#|id)\b|\bref\s*(?:no|#)\b|\butr\b|\bupi\s*ref\b|\brrn\b|"
    r"\bauth\s*(?:code|id)\b|\bterminal\b|\bcashier\b|\bwaiter\b|\btable\s*(?:no|#|:)?\b|"
    r"\bcounter\b|\bbilled\s*by\b|\bpos\s*:|\bprinted\s*on\b|\bcust(?:omer)?\s*(?:name|id|mob)\b|"
    r"\bph(?:one)?\s*[:.]|\bmob(?:ile)?\s*[:.]|\btel\s*[:.]|\bemail\b|\bwww\.|\.com\b|"
    r"\bthank\s*you\b|\bvisit\s*again\b|\bhave\s*a\s*(?:nice|good)\b|\bterms\s*&?\s*cond|"
    r"\be\.?\s*&?\s*o\.?\s*e\.?\b|\bsubject\s*to\b|\bno\s+exchange\b|\bno\s+refund\b|"
    r"\bgoods\s+once\s+sold\b|\bpowered\s+by\b|\bthis\s+is\s+a?\s*computer\b|"
    r"\btotal\s*(?:no\.?\s*of\s*)?(?:items?|qty|quantity|pcs|units)\b|"
    r"\bno\.?\s*of\s*items\b|\bitem\s*count\b|\bbarcode\b|\bdate\s*:|\btime\s*:)",
    re.I,
)

_TABLE_HEADER_RE = re.compile(
    r"\b(particulars?|description|item\s*name|items?|product|menu\s*item)\b"
    r".*\b(qty|quantity|rate|mrp|price|amt|amount|value|total|hsn)\b",
    re.I,
)

_PURE_COL_HEADER_RE = re.compile(
    r"^[\s|./-]*(sr\.?|sl\.?|s\.no\.?|no\.?|item(?:\s+(?:name|description|details))?|particulars?|description|qty|quantity|"
    r"rate|mrp|price|unit|amt|amount|total|hsn|disc|tax|gst|%)[\s|./-]*$",
    re.I,
)

_GRAND_TOTAL_RE = re.compile(
    r"\b(grand\s*total|net\s*(?:payable|amount|amt|total)|amount\s*payable|"
    r"bill\s*(?:total|amount|amt)|invoice\s*(?:total|value|amount)|final\s*(?:total|amount)|"
    r"total\s*(?:payable|due|amount|amt|bill|value)|to\s*pay|balance\s*due|"
    r"total\s*(?:rs|inr|₹)?)\b",
    re.I,
)

_SUBTOTAL_RE = re.compile(
    r"\b(sub\s*[-–]?\s*total|gross\s*(?:total|amount|amt)|taxable\s*(?:value|amount|amt)|"
    r"item\s*total|total\s*before\s*tax|food\s*total|amount\s*before\s*tax)\b",
    re.I,
)

_TAX_RE = re.compile(
    r"(\b(?:cgst|sgst|igst|utgst)|\b(?:gst|vat|cess|service\s*tax|total\s*tax|taxes|tax\s*@|"
    r"tax\s*amount|tax\s*amt)\b)",
    re.I,
)

_DISCOUNT_RE = re.compile(
    r"\b(discount|disc\b|instant\s*off|promo|coupon\s*(?:off|disc)|cashback|"
    r"loyalty\s*disc|offer\s*disc|less\s*:|minus)\b",
    re.I,
)

_SAVINGS_INFO_RE = re.compile(
    r"\b(you\s*saved|your\s*savings?|total\s*savings?|mrp\s*savings?|saved\s*rs|"
    r"savings?\s*on\s*mrp|saving\s*[:₹r])\b",
    re.I,
)

_ROUND_OFF_RE = re.compile(r"\b(round\s*[-–]?\s*off|rounding|rnd\s*off|r\.?\s*off)\b", re.I)

_PAYMENT_RE = re.compile(
    r"\b(cash\s*(?:paid|tender(?:ed)?|received|recvd)?|amount\s*paid|amt\s*paid|"
    r"tender(?:ed)?|change\s*(?:due|return|given)?|balance\s*(?:cash|return)?|"
    r"paid\s*(?:by|via)|upi\b|gpay|google\s*pay|phonepe|paytm|bhim|neft|imps|"
    r"credit\s*card|debit\s*card|card\s*(?:payment|sale|ending)|mastercard|visa\b|rupay\b|"
    r"received\s*rs|wallet\s*paid|netbanking)\b",
    re.I,
)

_ADDRESS_HINT_RE = re.compile(
    r"(\broad\b|\brd\.?\b|\bstreet\b|\bst\.?\b|\blane\b|\bnagar\b|\bmarg\b|"
    r"\bfloor\b|\bplot\s*no\b|\bshop\s*no\b|\bopp\.?\b|\bnear\b|\bbehind\b|"
    r"\bpin\s*[:\-]?\s*\d{6}\b|\bmaharashtra\b|\bkarnataka\b|\bdelhi\b|\bgujarat\b|"
    r"\bsangli\b|\bpune\b|\bmumbai\b|\bkolhapur\b|\bichalkaranji\b|\bmiraj\b|"
    r"\bbengaluru\b|\bhyderabad\b|\bchennai\b|\b\d{6}\b)",
    re.I,
)

_CURRENCY_PREFIX = r"(?:₹|Rs\.?|INR|Re\.?|\bRs\b)"
_NUM_TOKEN_RE = re.compile(
    rf"(?P<sign>[-+])?\s*(?:{_CURRENCY_PREFIX}\s*)?(?P<num>\d{{1,3}}(?:,\d{{2,3}})+(?:\.\d{{1,2}})?|\d+(?:\.\d{{1,2}})?)\s*(?:/-)?",
    re.I,
)
_EXACT_NUM_TOKEN_RE = re.compile(
    r"^(?P<sign>[-+])?(?:[₹]|[Rr][Ss]\.?|[Ii][Nn][Rr]|[Rr][Ee]\.?)?(?P<num>(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?)(?:/-)?(?:(?<=\.\d\d)[TEGAB]|[*#])?$"
)
_QXRATE_RE = re.compile(
    r"^(?P<qty>\d+(?:\.\d{1,3})?)\s*(?:kgs?|gms?|g|l|ltrs?|ml|pcs?|nos?|pkt|pkts|strips?|tabs?|units?)?\s*"
    r"[xX×@*]\s*(?:₹|rs\.?|inr)?\s*(?P<rate>\d+(?:,\d{2,3})*(?:\.\d{1,2})?)"
    r"(?:\s*(?:=|\s)\s*(?:₹|rs\.?|inr)?\s*(?P<total>\d+(?:,\d{2,3})*(?:\.\d{1,2})?)(?:/-)?)?[tegab*#]?$",
    re.I,
)
_INLINE_QXRATE_RE = re.compile(
    r"(?P<name>.*?)\s+(?P<qty>\d+(?:\.\d{1,3})?)\s*(?:kgs?|gms?|g|l|ltrs?|ml|pcs?|nos?|pkt|strips?)?\s*"
    r"[xX×@*]\s*(?:₹|rs\.?|inr)?\s*(?P<rate>\d+(?:,\d{2,3})*(?:\.\d{1,2})?)"
    r"(?:\s*(?:=|\s)\s*(?:₹|rs\.?|inr)?\s*(?P<total>\d+(?:,\d{2,3})*(?:\.\d{1,2})?)(?:/-)?)?\s*[tegab*#]?$",
    re.I,
)


def _clean_line(line: str) -> str:
    txt = line.replace("\u00a0", " ").replace("\u20b9", "₹").replace("`", "").strip()
    txt = re.sub(r"[|│¦]", "  ", txt)
    # Fix common OCR rupee artifacts before digits: "Rs, 45.00" or "R5. 45.00"
    txt = re.sub(r"\bR[s5$][.,:]?\s*(?=\d)", "Rs.", txt)
    # Fix decimal letter O typo inside numbers: "12O.00" -> "120.00", "45.O0" -> "45.00"
    txt = re.sub(r"(?<=\d)[Oo](?=\d|\.|$)", "0", txt)
    txt = re.sub(r"(?<=\.)[Oo]{1,2}\b", "00", txt)
    # Fix comma used as decimal: "45,50" -> "45.50" (only when 2 decimals after comma)
    txt = re.sub(r"(\d),(\d{2})(?!\d)", r"\1.\2", txt)
    txt = re.sub(r"\s{3,}", "  ", txt)
    return txt.strip()


def _parse_float(raw: str) -> Optional[float]:
    if not raw:
        return None
    s = raw.replace(",", "").replace("₹", "").replace("/-", "").strip()
    s = re.sub(r"(?i)(rs\.?|inr|re\.?)", "", s).strip()
    s = re.sub(r"[tegabTEGAB*#]+$", "", s).strip()
    try:
        return float(s)
    except ValueError:
        return None


def _last_money_value(line: str, allow_signed: bool = False) -> Optional[float]:
    """Extract the rightmost plausible money figure on a summary line."""
    # Ignore percentage expressions like "CGST 2.5%" when hunting the rupee value
    stripped = re.sub(r"\b\d+(?:\.\d+)?\s*%", " ", line)
    stripped = re.sub(r"\b\d{2}:\d{2}(?::\d{2})?\b", " ", stripped)
    matches = list(_NUM_TOKEN_RE.finditer(stripped))
    if not matches:
        return None
    for m in reversed(matches):
        val = _parse_float(m.group("num"))
        if val is None:
            continue
        if val > 500_000:
            continue
        if allow_signed and m.group("sign") == "-":
            return -val
        return val
    return None


def normalize_date_str(text: str) -> Optional[str]:
    if not text:
        return None
    # YYYY-MM-DD or YYYY/MM/DD
    m = re.search(r"\b(20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])\b", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    # DD/MM/YYYY or DD-MM-YY or DD.MM.YYYY
    m = re.search(r"\b(0?[1-9]|[12]\d|3[01])[-/.](0?[1-9]|1[0-2])[-/.](20\d{2}|\d{2})\b", text)
    if m:
        dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if yy < 100:
            yy += 2000
        if 2000 <= yy <= 2035:
            return f"{yy:04d}-{mm:02d}-{dd:02d}"
    # DD Mon YYYY (e.g. 19 Dec 2026)
    m = re.search(
        r"\b(0?[1-9]|[12]\d|3[01])[\s\-]+([A-Za-z]{3,9})[,\s\-]+(20\d{2}|\d{2})\b",
        text,
    )
    if m:
        mon = _MONTHS.get(m.group(2).lower())
        if mon:
            dd = int(m.group(1))
            yy = int(m.group(3))
            if yy < 100:
                yy += 2000
            if 2000 <= yy <= 2035:
                return f"{yy:04d}-{mon:02d}-{dd:02d}"
    return None


def _is_separator_line(line: str) -> bool:
    return bool(re.fullmatch(r"[\s\-_=*~.:/\\+|#]{3,}", line))


def _is_mostly_phone_or_id(line: str) -> bool:
    digits = sum(ch.isdigit() for ch in line)
    letters = sum(ch.isalpha() for ch in line)
    if digits >= 8 and letters <= 4:
        return True
    if re.search(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", line):
        return True  # GSTIN format
    return False


def _detect_merchant(lines: List[str]) -> str:
    candidates = []
    for ln in lines[:8]:
        s = ln.strip(" -_=*|:")
        if len(s) < 3 or _is_separator_line(s):
            continue
        if _SKIP_HEADER_WORDS.match(s):
            continue
        if _METADATA_RE.search(s) or _is_mostly_phone_or_id(s):
            continue
        if _TABLE_HEADER_RE.search(s) or _PURE_COL_HEADER_RE.match(s):
            break
        if _ADDRESS_HINT_RE.search(s) and len(candidates) >= 1:
            continue
        if normalize_date_str(s) and sum(c.isalpha() for c in s) < 5:
            continue
        # Skip lines that are clearly item+price rows
        if re.search(r"\d+\.\d{2}\s*$", s):
            break
        if sum(ch.isalpha() for ch in s) >= 3:
            candidates.append(s)
            if len(candidates) >= 2:
                break

    if not candidates:
        return "Unknown Merchant"
    # Merge short generic prefix like "HOTEL" + "ANNAPURNA" or "SRI" + "BALAJI MEDICALS"
    first = candidates[0]
    if (
        len(candidates) >= 2
        and len(first.split()) == 1
        and first.upper() in {"HOTEL", "CAFE", "THE", "NEW", "SRI", "SHREE", "SHRI", "M/S", "DR"}
        and not _ADDRESS_HINT_RE.search(candidates[1])
    ):
        return f"{first} {candidates[1]}".title() if first.isupper() else f"{first} {candidates[1]}"
    return first.title() if first.isupper() and len(first) > 4 else first


def _strip_item_prefixes(name: str) -> str:
    s = name.strip(" -–—:|•.*")
    # Remove leading serial number like "1.", "02)", "3 "
    s = re.sub(r"^\d{1,3}[\.)]\s+", "", s)
    s = re.sub(r"^\d{1,2}\s+(?=[A-Za-z]{2,})", "", s)
    # Remove a leading HSN / item code such as "1905 PARLE G" or "8901063 AMUL"
    s = re.sub(r"^\d{4,8}\s+(?=[A-Za-z])", "", s)
    # Remove trailing barcode/HSN code blocks (4 to 14 digit standalone numbers)
    s = re.sub(r"\s+\b\d{4,14}\b\s*$", "", s)
    # Remove standalone trailing unit marker if left dangling
    s = re.sub(r"\s+[|-]+\s*$", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return _fix_ocr_name(s)


def _fix_ocr_name(s: str) -> str:
    """OCR often reads the letter O as zero inside words: SHAMP00 -> SHAMPOO, T00R -> TOOR."""
    return re.sub(r"(?<=[A-Za-z])0+(?=[A-Za-z]|\b)", lambda m: "O" * len(m.group()), s)


def _looks_like_item_name(name: str) -> bool:
    if not name or len(name) < 2:
        return False
    alpha = sum(ch.isalpha() for ch in name)
    if alpha < 2:
        return False
    if _PURE_COL_HEADER_RE.match(name):
        return False
    if _METADATA_RE.search(name) or _SKIP_HEADER_WORDS.match(name):
        return False
    if _TAX_RE.search(name) or _SUBTOTAL_RE.search(name) or _ROUND_OFF_RE.search(name):
        return False
    if _PAYMENT_RE.search(name) or _SAVINGS_INFO_RE.search(name):
        return False
    if _GRAND_TOTAL_RE.search(name) and len(name.split()) <= 4:
        return False
    if _DISCOUNT_RE.search(name) and len(name.split()) <= 4:
        return False
    return True


def _disambiguate_numbers(
    nums: List[Tuple[str, float, bool]], strict: bool = False
) -> Optional[Tuple[float, float, float]]:
    """
    Given trailing numeric tokens [(raw, value, has_decimal), ...],
    return (qty, unit_price, line_total) using arithmetic consistency.
    Ideal for Indian receipts: [MRP, Qty, Rate, Amt], [Qty, Rate, Amt], [MRP, Amt], etc.
    """
    if not nums:
        return None

    # Drop leading huge barcode/HSN codes (4+ digit integers like 8901234567 or 2106)
    while len(nums) >= 2 and (not nums[0][2]) and nums[0][1] >= 1000:
        nums = nums[1:]

    if len(nums) == 1:
        val = nums[0][1]
        if val <= 0 or val > 250_000:
            return None
        return (1.0, val, val)

    # 4 numbers: e.g. [MRP, Qty, Rate, Total] or [Qty, MRP, Rate, Total]
    if len(nums) >= 4:
        tail4 = nums[-4:]
        _, n0, d0 = tail4[0]
        _, n1, d1 = tail4[1]
        _, n2, d2 = tail4[2]
        _, n3, d3 = tail4[3]
        # [MRP, Qty, Rate, Total]
        if 0 < n1 <= 200 and n2 > 0 and n3 > 0 and abs(n1 * n2 - n3) <= max(0.5, 0.02 * n3):
            return (n1, n2, n3)
        # [Qty, MRP, Rate, Total]
        if 0 < n0 <= 200 and n2 > 0 and n3 > 0 and abs(n0 * n2 - n3) <= max(0.5, 0.02 * n3):
            return (n0, n2, n3)
        # [MRP, Rate, Qty, Total]
        if 0 < n2 <= 200 and n1 > 0 and n3 > 0 and abs(n1 * n2 - n3) <= max(0.5, 0.02 * n3):
            return (n2, n1, n3)
        # Nothing is arithmetically consistent: keep best-effort [Qty, Rate, Total] and let the
        # row validator flag it, rather than silently pretending qty = 1.
        nums = tail4[-3:]

    if len(nums) == 3:
        (_, a, da), (_, b, db), (_, c, dc) = nums
        if c <= 0 or c > 250_000:
            return None
        # [Qty, Rate, Total]
        if 0 < a <= 200 and b > 0 and abs(a * b - c) <= max(0.5, 0.02 * c):
            return (a, b, c)
        # [Rate, Qty, Total]
        if 0 < b <= 200 and a > 0 and abs(a * b - c) <= max(0.5, 0.02 * c):
            return (b, a, c)
        # [MRP, Rate, Total] where Rate == Total (single unit with MRP shown)
        if abs(b - c) <= 0.05 and a >= c:
            return (1.0, c, c)
        # Inconsistent triple: [Qty, Rate, Total] with a plausible whole-number qty -> keep it so the
        # validator can flag/repair it instead of hiding the problem behind qty = 1.
        # [MRP, Rate, Total] where the qty column was dropped by OCR: qty = Total / Rate
        if a >= b > 0 and c > b:
            qq = c / b
            if abs(qq - round(qq)) < 0.01 and 2 <= round(qq) <= 99:
                return (float(round(qq)), b, c)
        if strict:
            return None
        if 0 < a <= 200 and abs(a - round(a)) < 1e-9 and b > 0 and b < c * 5:
            return (a, b, c)
        return (1.0, c, c)

    # len == 2
    (_, a, da), (_, b, db) = nums
    if b <= 0 or b > 250_000:
        return None
    # [Qty, LineTotal] where a is small non-decimal (or clean .5) qty and b >= a
    if (not da or a in {0.5, 1.5, 2.5, 3.5}) and 0 < a <= 50 and b >= a:
        return (a, round(b / a, 2), b)
    # [MRP, SellingPrice] where MRP >= SellingPrice
    if da and db and a > b:
        return (1.0, b, b)
    # [UnitRate, LineTotal] where LineTotal is an exact small multiple of UnitRate
    if a > 0 and b >= a:
        ratio = b / a
        if 1 <= round(ratio) <= 50 and abs(ratio - round(ratio)) < 0.02:
            return (float(round(ratio)), a, b)
    if strict:
        return None
    return (1.0, b, b)


def _split_trailing_numbers(line: str) -> Tuple[str, List[Tuple[str, float, bool]]]:
    """Split a receipt line into (left_text, trailing_numeric_tokens)."""
    tokens = line.split()
    nums: List[Tuple[str, float, bool]] = []
    cut = len(tokens)
    for i in range(len(tokens) - 1, -1, -1):
        tok = tokens[i]
        # Skip standalone currency labels right before a number (e.g. "Rs." "68.00")
        if re.fullmatch(r"(?i)(?:₹|rs\.?|inr|re\.?|mrp|rate|amt|qty|nos?|pcs?)", tok):
            cut = i
            continue
        if re.fullmatch(r"\d+\.\d+\.\d{1,2}", tok):  # two columns glued by OCR, e.g. "0.5145.00"
            nums.insert(0, (tok, float(re.search(r"\d+\.\d{1,2}$", tok).group()), True))
            cut = i
            continue
        m = _EXACT_NUM_TOKEN_RE.match(tok)
        if m:
            raw_n = m.group("num")
            val = _parse_float(raw_n)
            if val is not None:
                nums.insert(0, (raw_n, val, "." in raw_n))
                cut = i
                continue
        break
    left_text = " ".join(tokens[:cut]).strip()
    return left_text, nums


def _split_merged_number(raw: str, total: float) -> Optional[Tuple[str, str]]:
    """OCR often glues neighbouring columns: '2445.00' = qty 2 + rate 445.00, '0.5145.00' = 0.5 + 145.00.
    Find the split where qty x rate equals the line total."""
    if "." not in raw or len(raw) < 4:
        return None
    for p in range(1, len(raw) - 3):
        left, right = raw[:p], raw[p:]
        if not re.fullmatch(r"\d+(?:\.\d{1,3})?", left) or not re.fullmatch(r"\d+\.\d{1,2}", right):
            continue
        q, r = float(left), float(right)
        if _qty_is_plausible(q) and item_is_consistent(q, r, total):
            return left, right
    return None


def _repair_merged_columns(nums: List[Tuple[str, float, bool]]) -> Optional[List[Tuple[str, float, bool]]]:
    if len(nums) < 2:
        return None
    total = nums[-1][1]
    for i in range(len(nums) - 2, -1, -1):
        sp = _split_merged_number(nums[i][0].replace(",", ""), total)
        if sp:
            ql, rr = sp
            return nums[:i] + [(ql, float(ql), "." in ql), (rr, float(rr), True)] + nums[i + 1:]
    return None


def _try_parse_item_line(line: str) -> Optional[BillItem]:
    """Attempt to parse a single complete line into a BillItem."""
    if len(line) < 4 or _is_separator_line(line):
        return None
    if _TABLE_HEADER_RE.search(line) or _PURE_COL_HEADER_RE.match(line):
        return None
    if _METADATA_RE.search(line) or _SAVINGS_INFO_RE.search(line):
        return None
    if _TAX_RE.search(line) or _SUBTOTAL_RE.search(line) or _ROUND_OFF_RE.search(line):
        return None
    if _PAYMENT_RE.search(line):
        return None
    # Summary lines (total / discount) handled by caller; double-guard here
    if re.search(r"^(?:grand\s*)?total\b|^net\s*(?:payable|amt|amount)\b|^discount\b|^disc\b", line, re.I):
        return None

    # Pattern 1: inline "Name   2 x 40.00   80.00" or "Name  1.5kg @ 60  90"
    m_qx = _INLINE_QXRATE_RE.match(line)
    # "DETTOL SOAP 3X75G" is a pack size (3 x 75 g), not a quantity x rate
    if m_qx and re.search(r"\d\s*[xX×]\s*\d+(?:\.\d+)?\s*(?:g|gm|gms|kg|ml|ltr|l)\s*$", line, re.I):
        m_qx = None
    if m_qx:
        name = _strip_item_prefixes(m_qx.group("name"))
        if _looks_like_item_name(name):
            qty = _parse_float(m_qx.group("qty")) or 1.0
            rate = _parse_float(m_qx.group("rate")) or 0.0
            tot = _parse_float(m_qx.group("total") or "") if m_qx.group("total") else round(qty * rate, 2)
            if tot is not None and 0 < tot <= 250_000:
                return BillItem(
                    item_name=name,
                    qty=round(qty, 3),
                    unit_price=round(rate, 2),
                    line_total=round(tot, 2),
                    raw_line=line,
                )

    # Pattern 2: multi-column trailing numbers ("Item Name   2   34.00   68.00")
    left, nums = _split_trailing_numbers(line)
    if not nums:
        return None
    # Avoid integer-only lone numbers that look like street/pin/table numbers unless separated by gap/currency
    if len(nums) == 1 and not nums[0][2]:
        has_currency = bool(re.search(r"(?:₹|rs\.?|inr|/-)", line, re.I))
        has_col_gap = bool(re.search(r"\s{2,}\d+(?:[tegab*#])?$", line, re.I))
        if not (has_currency or has_col_gap):
            return None
        if nums[0][1] >= 10000:  # likely PIN code or invoice/phone number
            return None

    # A glued unit like "2kg" / "3pcs" right before two numbers is the quantity only when
    # qty x rate = amount; otherwise it is part of the product name ("Surf Excel 1KG").
    glued_qty: Optional[float] = None
    if len(nums) == 2 and left:
        parts = left.split()
        gm = re.fullmatch(
            r"(\d+(?:\.\d{1,3})?)(?:pc|pcs|nos?|pkt|pkts|strips?|kgs?|l|ltr|ltrs)", parts[-1], re.I
        ) if parts else None
        if gm:
            gq = float(gm.group(1))
            if gq > 0 and abs(gq - 1.0) > 1e-9 and abs(gq * nums[0][1] - nums[1][1]) <= max(0.11, 0.004 * nums[1][1]):
                glued_qty = gq
                left = " ".join(parts[:-1])

    name = _strip_item_prefixes(left)
    if not _looks_like_item_name(name):
        return None

    if glued_qty is not None:
        return BillItem(
            item_name=name,
            qty=round(glued_qty, 3),
            unit_price=round(nums[0][1], 2),
            line_total=round(nums[1][1], 2),
            raw_line=line,
        )

    disamb = _disambiguate_numbers(nums, strict=True)
    if disamb is None:
        fixed_nums = _repair_merged_columns(nums)
        if fixed_nums is not None:
            disamb = _disambiguate_numbers(fixed_nums, strict=True)
    if disamb is None:
        disamb = _disambiguate_numbers(nums)
    if disamb is None:
        return None
    qty, rate, tot = disamb
    if tot <= 0 or tot > 250_000:
        return None
    return BillItem(
        item_name=name,
        qty=round(qty, 3),
        unit_price=round(rate, 2),
        line_total=round(tot, 2),
        raw_line=line,
    )


def _try_parse_continuation_numbers(line: str) -> Optional[Tuple[float, float, float]]:
    """Parse a wrapped line 2 like '2 x 45.00  90.00' or '2  45.00  90.00' or 'MRP 165.00  145.00'."""
    s = re.sub(r"(?i)\b(?:mrp|rate|qty|amt|rs\.?|inr|₹|pcs?|nos?)\b[:.]?", " ", line).strip()
    m = _QXRATE_RE.match(s)
    if m:
        qty = _parse_float(m.group("qty")) or 1.0
        rate = _parse_float(m.group("rate")) or 0.0
        tot = _parse_float(m.group("total") or "") if m.group("total") else round(qty * rate, 2)
        if tot and 0 < tot <= 250_000:
            return (round(qty, 3), round(rate, 2), round(tot, 2))
    left, nums = _split_trailing_numbers(s)
    if left == "" and nums:
        # Don't accidentally glue a lone phone number / date / integer ID
        if len(nums) == 1 and (not nums[0][2] or nums[0][1] >= 250_000):
            return None
        res = _disambiguate_numbers(nums)
        if res and 0 < res[2] <= 250_000:
            return (round(res[0], 3), round(res[1], 2), round(res[2], 2))
    return None


def infer_category(merchant_name: str, full_text: str) -> str:
    m_low = (merchant_name or "").lower()
    b_low = (full_text or "").lower()
    rules = [
        ("Medical", ["pharmacy", "medical", "chemist", "apollo", "medplus", "hospital", "clinic", "tablet", "capsule", "syrup", "dolo", "paracetamol", "diagnostic", "lab"]),
        ("Groceries", ["dmart", "d-mart", "avenue supermarts", "reliance smart", "supermart", "bigbasket", "blinkit", "zepto", "instamart", "kirana", "supermarket", "mart", "fresh", "amul", "milk", "atta", "dal", "rice", "vegetable", "grocery", "provisions", "oil 1l", "biscuit", "salt 1kg"]),
        ("Food & Dining", ["cafe", "restaurant", "hotel", "bakery", "sweets", "pizza", "burger", "domino", "kfc", "mcdonald", "starbucks", "swiggy", "zomato", "dosa", "biryani", "coffee", "tea", "chai", "thali", "paratha", "noodles", "momos", "canteen", "mess", "dine", "naan", "masala"]),
        ("Transport", ["petrol", "diesel", "hpcl", "bpcl", "indian oil", "uber", "ola", "rapido", "msrtc", "irctc", "railway", "metro", "toll", "fastag", "parking", "fuel"]),
        ("Utilities", ["electricity", "mseb", "mahavitaran", "water bill", "broadband", "jio", "airtel", "bsnl", "indane", "hp gas", "recharge", "mobile bill"]),
        ("Education", ["book", "stationery", "xerox", "print", "tuition", "college", "university", "course", "notebook", "calculator", "exam fee"]),
        ("Entertainment", ["cinema", "cineplex", "pvr", "inox", "bookmyshow", "movie", "ticket", "netflix", "spotify", "bowling"]),
        ("Shopping", ["amazon", "flipkart", "myntra", "zudio", "westside", "trends", "decathlon", "apparel", "shirt", "shoes", "electronics", "croma", "reliance digital"]),
    ]
    best_cat, best_score = "Other", 0
    for cat, kws in rules:
        score = 0
        for kw in kws:
            if kw in m_low:
                score += 4
            elif kw in b_low:
                score += 1
        if score > best_score:
            best_score = score
            best_cat = cat
    return best_cat

def parse_receipt_text(raw_text: str) -> ParsedBill:
    """Parse OCR / digital receipt text into merchant, date, totals, and every line item."""
    raw_lines = [_clean_line(ln) for ln in (raw_text or "").splitlines()]
    lines = [ln for ln in raw_lines if ln]

    bill = ParsedBill()
    if not lines:
        bill.refresh_totals()
        return bill

    bill.merchant_name = _detect_merchant(lines)

    # Extract bill date (scan top 15 lines first, then entire receipt)
    for ln in lines[:15] + lines[15:]:
        dt = normalize_date_str(ln)
        if dt:
            bill.bill_date = dt
            break

    # Extract totals, taxes, discounts, and line items
    seen_grand_candidates: List[Tuple[int, float]] = []  # (priority, value)
    tax_sum = 0.0
    explicit_total_tax: Optional[float] = None
    discount_sum = 0.0
    pending_name: Optional[str] = None
    in_items_zone = False
    after_grand_total = False

    for line_idx, ln in enumerate(lines):
        if _is_separator_line(ln):
            pending_name = None
            continue

        # Detect start of item table
        if _TABLE_HEADER_RE.search(ln) or _PURE_COL_HEADER_RE.match(ln):
            in_items_zone = True
            pending_name = None
            continue

        # Ignore informational savings lines so we don't double-subtract
        if _SAVINGS_INFO_RE.search(ln):
            pending_name = None
            continue

        # Tax lines (CGST / SGST / IGST / GST / VAT / Cess)
        if _TAX_RE.search(ln) and not re.search(r"^\s*gstin\b", ln, re.I):
            val = _last_money_value(ln)
            if val is not None and 0 < val <= 100_000:
                if re.search(r"\b(total\s*tax|total\s*gst|tax\s*total)\b", ln, re.I):
                    explicit_total_tax = val
                elif not re.search(r"\bgst\s*no\b", ln, re.I):
                    # Handle "CGST 2.5% 10.00  SGST 2.5% 10.00" on same line
                    paired = re.findall(r"(?:cgst|sgst|igst|utgst|cess|vat)[^0-9]*?(?:\d+(?:\.\d+)?%\s*)?(\d+(?:,\d{2,3})*\.\d{1,2})", ln, re.I)
                    if len(paired) >= 2:
                        tax_sum += sum(_parse_float(p) or 0.0 for p in paired)
                    else:
                        tax_sum += val
            pending_name = None
            continue

        # Round-off line
        if _ROUND_OFF_RE.search(ln):
            val = _last_money_value(ln, allow_signed=True)
            if val is not None and abs(val) <= 10.0:
                bill.round_off = round(val, 2)
            pending_name = None
            continue

        # Subtotal line
        if _SUBTOTAL_RE.search(ln):
            val = _last_money_value(ln)
            if val is not None and val > 0:
                bill.subtotal = round(val, 2)
            pending_name = None
            continue

        # Grand total / Net payable line (also handles "TOTAL QTY: 5   680.00")
        if _GRAND_TOTAL_RE.search(ln) and not _PAYMENT_RE.search(ln):
            val = _last_money_value(ln)
            # Avoid picking bare item count on "Total Qty: 5" (when no decimal/currency and value <= 30)
            is_qty_only = bool(re.search(r"\b(total\s*(?:qty|items?|pcs?)|no\.?\s*of\s*items?)\b", ln, re.I))
            if is_qty_only:
                # Only treat as total if there are 2+ numbers and last has decimals or currency
                all_m = list(_NUM_TOKEN_RE.finditer(ln))
                if len(all_m) >= 2 and ("." in all_m[-1].group("num") or re.search(r"₹|rs\.?|inr", ln, re.I)):
                    seen_grand_candidates.append((3, val or 0.0))
                    after_grand_total = True
                pending_name = None
                continue

            if val is not None and val > 0:
                prio = 3 if re.search(r"(grand\s*total|net\s*payable|amount\s*payable|to\s*pay|bill\s*total)", ln, re.I) else 2
                seen_grand_candidates.append((prio, round(val, 2)))
                after_grand_total = True
            pending_name = None
            continue

        # Discount line
        if _DISCOUNT_RE.search(ln):
            val = _last_money_value(ln)
            val = abs(val) if val is not None else None
            if val is not None and 0 < val <= 100_000 and "%" not in ln.split()[-1]:
                discount_sum += val
            pending_name = None
            continue

        # Skip payment/footer/metadata lines
        if _PAYMENT_RE.search(ln) or _METADATA_RE.search(ln) or _SKIP_HEADER_WORDS.match(ln):
            pending_name = None
            continue

        # Skip lines after Grand Total so footer/change numbers don't turn into items
        if after_grand_total:
            continue

        # Skip merchant/address header lines before items begin
        if not in_items_zone and _ADDRESS_HINT_RE.search(ln) and not re.search(r"\d+\.\d{2}\s*$", ln):
            continue
        if not in_items_zone and ln.strip(" -_=*|:") == bill.merchant_name:
            continue
        if not in_items_zone and normalize_date_str(ln) and not re.search(r"\d+\.\d{2}\s*$", ln):
            continue

        # Check if this line is a wrapped numeric continuation for `pending_name`
        if pending_name:
            cont = _try_parse_continuation_numbers(ln)
            if cont is not None:
                qty, rate, tot = cont
                bill.items.append(
                    BillItem(
                        item_name=pending_name,
                        qty=qty,
                        unit_price=rate,
                        line_total=tot,
                        raw_line=f"{pending_name} | {ln}",
                    )
                )
                in_items_zone = True
                pending_name = None
                continue

        # Try full single-line item parse
        parsed_item = _try_parse_item_line(ln)
        if parsed_item is not None:
            bill.items.append(parsed_item)
            in_items_zone = True
            pending_name = None
            continue

        # Otherwise remember candidate wrapped item name (only once past header/date OR looks like product)
        clean_cand = _strip_item_prefixes(ln)
        # Even without a table header, a name line directly followed by a clean "2 x 45.00  90.00"
        # line is the start of a wrapped item.
        next_is_qty_line = False
        if line_idx + 1 < len(lines):
            nxt = _try_parse_continuation_numbers(lines[line_idx + 1])
            next_is_qty_line = nxt is not None and item_is_consistent(*nxt)
        if next_is_qty_line:
            in_items_zone = True
        if (
            in_items_zone
            and _looks_like_item_name(clean_cand)
            and not _ADDRESS_HINT_RE.search(clean_cand)
            and not re.search(r"\b\d{6,}\b", clean_cand)
            and 3 <= len(clean_cand) <= 60
        ):
            pending_name = clean_cand
        else:
            pending_name = None

    bill.tax_amount = round(explicit_total_tax if explicit_total_tax is not None else tax_sum, 2)
    bill.discount_amount = round(discount_sum, 2)

    if seen_grand_candidates:
        # Prefer highest priority, then last occurrence (Grand Total is normally bottom-most)
        best_prio = max(p for p, _ in seen_grand_candidates)
        best_vals = [v for p, v in seen_grand_candidates if p == best_prio]
        bill.total_amount = round(best_vals[-1], 2)

    bill.total_detected = bool(seen_grand_candidates) and bill.total_amount > 0
    bill.category = infer_category(bill.merchant_name, raw_text)
    validate_and_repair_items(bill)
    bill.refresh_totals()
    return bill


# ---------------------------------------------------------------------------
# Row validation:  qty x rate = amount,  and  sum(items) = bill total
# ---------------------------------------------------------------------------

def item_is_consistent(qty: float, rate: float, total: float) -> bool:
    if qty <= 0 or rate <= 0 or total <= 0:
        return False
    return abs(qty * rate - total) <= max(0.11, 0.004 * total)


def _qty_is_plausible(q: float) -> bool:
    """Whole numbers, or weights in steps of 0.05 (0.35 kg, 1.2 kg)."""
    if q <= 0 or q > 999:
        return False
    if abs(q - round(q)) < 0.005:
        return True
    return q <= 50 and abs(q * 20 - round(q * 20)) < 0.02


def _row_repair_options(it: BillItem) -> List[Tuple[float, float, float]]:
    """Possible corrected (qty, rate, total) triples for an inconsistent row, most likely first."""
    q, r, t = float(it.qty), float(it.unit_price), float(it.line_total)
    opts: List[Tuple[float, float, float]] = []
    if r > 0 and t > 0:  # amount & rate are right, qty was misread
        qq = t / r
        if _qty_is_plausible(qq):
            opts.append((round(qq, 3), r, t))
    if q > 0 and r > 0:  # qty & rate are right, amount was misread
        opts.append((q, r, round(q * r, 2)))
    if q > 0 and t > 0:  # qty & amount are right, rate was misread
        opts.append((q, round(t / q, 2), t))
    return opts


def validate_and_repair_items(bill: ParsedBill) -> None:
    """Mark every row ok / fixed / check and repair misread numbers using the bill total as the referee."""
    items = bill.items
    bad: List[int] = []
    for i, it in enumerate(items):
        it.check = "ok" if item_is_consistent(it.qty, it.unit_price, it.line_total) else "check"
        if it.check == "check":
            bad.append(i)
    if not bad:
        return

    options = {i: _row_repair_options(items[i]) for i in bad}
    fixable = [i for i in bad if options[i]]
    if not fixable:
        return

    good_sum = sum(items[i].line_total for i in range(len(items)) if i not in fixable)
    targets: List[float] = []
    if bill.total_detected and bill.total_amount > 0:
        T = bill.total_amount
        targets = [T, T - bill.tax_amount + bill.discount_amount - bill.round_off, T + bill.discount_amount - bill.round_off]

    def err(total_sum: float) -> float:
        return min(abs(total_sum - t) for t in targets) if targets else 0.0

    choice: Dict[int, int] = {i: 0 for i in fixable}
    if targets and len(fixable) <= 8:
        import itertools

        best = None
        ranges = [range(len(options[i])) for i in fixable]
        for combo in itertools.product(*ranges):
            tot = good_sum + sum(options[i][c][2] for i, c in zip(fixable, combo))
            key = (round(err(tot), 2), sum(combo))
            if best is None or key < best[0]:
                best = (key, combo)
        if best is not None:
            choice = {i: c for i, c in zip(fixable, best[1])}

    for i in fixable:
        q, r, t = options[i][choice[i]]
        items[i].qty, items[i].unit_price, items[i].line_total = q, r, t
        items[i].check = "fixed"


def score_parse(p: ParsedBill, n_lines: int = 0) -> float:
    """How trustworthy is this parse? Used to pick the best of several OCR passes."""
    n = len(p.items)
    if n == 0:
        return 0.01 * n_lines
    consistent = sum(1 for it in p.items if it.check == "ok")
    fixed = sum(1 for it in p.items if it.check == "fixed")
    score = consistent * 1.0 + fixed * 0.5 + 0.2 * n
    if p.total_detected:
        if p.reconciliation_status == "exact":
            score += 5 + 0.6 * n
        elif p.reconciliation_status == "close":
            score += 3 + 0.3 * n
        elif p.reconciliation_status == "mismatch" and p.total_amount > 0:
            score -= min(5.0, 5.0 * abs(p.reconciliation_diff) / p.total_amount)
    return score


def parse_is_excellent(p: ParsedBill) -> bool:
    if not p.items or not p.total_detected:
        return False
    if p.reconciliation_status not in ("exact", "close"):
        return False
    return all(it.check in ("ok", "fixed") for it in p.items)


# ---------------------------------------------------------------------------
# SQLite storage (works standalone OR inside an existing PocketPulse .db file)
# ---------------------------------------------------------------------------

class BillDatabase:
    def __init__(self, db_path: str = "pocketpulse_bills.db", upload_dir: str = "uploads/bills"):
        self.db_path = Path(db_path)
        self.upload_dir = Path(upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS pp_bills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    merchant_name TEXT NOT NULL,
                    bill_date TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Other',
                    subtotal REAL NOT NULL DEFAULT 0,
                    tax_amount REAL NOT NULL DEFAULT 0,
                    discount_amount REAL NOT NULL DEFAULT 0,
                    round_off REAL NOT NULL DEFAULT 0,
                    total_amount REAL NOT NULL DEFAULT 0,
                    raw_text TEXT NOT NULL DEFAULT '',
                    image_path TEXT,
                    ocr_engine TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pp_bill_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bill_id INTEGER NOT NULL,
                    line_order INTEGER NOT NULL DEFAULT 0,
                    item_name TEXT NOT NULL,
                    qty REAL NOT NULL DEFAULT 1,
                    unit_price REAL NOT NULL DEFAULT 0,
                    line_total REAL NOT NULL DEFAULT 0,
                    raw_line TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (bill_id) REFERENCES pp_bills(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS pp_expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    merchant_name TEXT NOT NULL,
                    expense_date TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Other',
                    total_amount REAL NOT NULL DEFAULT 0,
                    item_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    bill_id INTEGER,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (bill_id) REFERENCES pp_bills(id) ON DELETE SET NULL
                );
                """
            )

    def _save_upload(self, file_bytes: Optional[bytes], filename: Optional[str]) -> Optional[str]:
        if not file_bytes:
            return None
        ext = Path(filename or "bill.png").suffix.lower() or ".png"
        if ext not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".pdf"}:
            ext = ".png"
        digest = hashlib.sha256(file_bytes).hexdigest()[:12]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = self.upload_dir / f"bill_{stamp}_{digest}{ext}"
        out_path.write_bytes(file_bytes)
        return str(out_path)

    def save_scanned_bill(
        self,
        parsed: ParsedBill,
        file_bytes: Optional[bytes] = None,
        filename: Optional[str] = None,
        raw_text: str = "",
        ocr_engine: str = "",
        notes: str = "",
    ) -> Tuple[int, int]:
        """Persist bill header, ALL individual scanned items, photo, and linked expense."""
        parsed.refresh_totals()
        now = datetime.now().isoformat(timespec="seconds")
        saved_path = self._save_upload(file_bytes, filename)

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pp_bills
                    (merchant_name, bill_date, category, subtotal, tax_amount,
                     discount_amount, round_off, total_amount, raw_text,
                     image_path, ocr_engine, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    parsed.merchant_name.strip() or "Unknown Merchant",
                    parsed.bill_date or date.today().isoformat(),
                    parsed.category or "Other",
                    float(parsed.subtotal),
                    float(parsed.tax_amount),
                    float(parsed.discount_amount),
                    float(parsed.round_off),
                    float(parsed.total_amount),
                    raw_text or "",
                    saved_path,
                    ocr_engine or "",
                    now,
                ),
            )
            bill_id = int(cur.lastrowid)

            for idx, item in enumerate(parsed.items, start=1):
                if not item.item_name.strip():
                    continue
                conn.execute(
                    """
                    INSERT INTO pp_bill_items
                        (bill_id, line_order, item_name, qty, unit_price, line_total, raw_line)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bill_id,
                        idx,
                        item.item_name.strip(),
                        float(item.qty),
                        float(item.unit_price),
                        float(item.line_total),
                        item.raw_line or "",
                    ),
                )

            item_count = sum(1 for it in parsed.items if it.item_name.strip())
            exp_cur = conn.execute(
                """
                INSERT INTO pp_expenses
                    (merchant_name, expense_date, category, total_amount,
                     item_count, notes, bill_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    parsed.merchant_name.strip() or "Unknown Merchant",
                    parsed.bill_date or date.today().isoformat(),
                    parsed.category or "Other",
                    float(parsed.total_amount),
                    item_count,
                    notes.strip(),
                    bill_id,
                    now,
                ),
            )
            expense_id = int(exp_cur.lastrowid)
        return bill_id, expense_id

    def save_manual_expense(
        self,
        merchant_name: str,
        expense_date: str,
        category: str,
        total_amount: float,
        notes: str = "",
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pp_expenses
                    (merchant_name, expense_date, category, total_amount,
                     item_count, notes, bill_id, created_at)
                VALUES (?, ?, ?, ?, 0, ?, NULL, ?)
                """,
                (
                    merchant_name.strip() or "Expense",
                    expense_date or date.today().isoformat(),
                    category or "Other",
                    round(float(total_amount), 2),
                    notes.strip(),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_expenses(self, search: str = "", category: str = "All") -> List[Dict[str, Any]]:
        query = "SELECT * FROM pp_expenses WHERE 1=1"
        params: List[Any] = []
        if category and category != "All":
            query += " AND category = ?"
            params.append(category)
        if search and search.strip():
            like = f"%{search.strip()}%"
            query += (
                " AND (merchant_name LIKE ? OR notes LIKE ? OR bill_id IN "
                "(SELECT bill_id FROM pp_bill_items WHERE item_name LIKE ?))"
            )
            params.extend([like, like, like])
        query += " ORDER BY expense_date DESC, id DESC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def get_bill_details(self, bill_id: Optional[int]) -> Optional[Dict[str, Any]]:
        if bill_id is None:
            return None
        with self._connect() as conn:
            bill = conn.execute("SELECT * FROM pp_bills WHERE id = ?", (int(bill_id),)).fetchone()
            if not bill:
                return None
            items = conn.execute(
                "SELECT * FROM pp_bill_items WHERE bill_id = ? ORDER BY line_order ASC, id ASC",
                (int(bill_id),),
            ).fetchall()
            out = dict(bill)
            out["items"] = [dict(it) for it in items]
            return out

    def update_bill_items(self, bill_id: int, items: List[BillItem], recalculate_total: bool = False) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM pp_bill_items WHERE bill_id = ?", (int(bill_id),))
            clean_items = [it for it in items if it.item_name.strip()]
            for idx, it in enumerate(clean_items, start=1):
                conn.execute(
                    """
                    INSERT INTO pp_bill_items
                        (bill_id, line_order, item_name, qty, unit_price, line_total, raw_line)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(bill_id),
                        idx,
                        it.item_name.strip(),
                        float(it.qty),
                        float(it.unit_price),
                        float(it.line_total),
                        it.raw_line or "",
                    ),
                )
            new_subtotal = round(sum(float(it.line_total) for it in clean_items), 2)
            conn.execute("UPDATE pp_bills SET subtotal = ? WHERE id = ?", (new_subtotal, int(bill_id)))
            conn.execute(
                "UPDATE pp_expenses SET item_count = ? WHERE bill_id = ?",
                (len(clean_items), int(bill_id)),
            )
            if recalculate_total:
                bill = conn.execute(
                    "SELECT tax_amount, discount_amount, round_off FROM pp_bills WHERE id = ?",
                    (int(bill_id),),
                ).fetchone()
                if bill:
                    new_total = round(
                        max(0.0, new_subtotal + bill["tax_amount"] - bill["discount_amount"] + bill["round_off"]),
                        2,
                    )
                    conn.execute("UPDATE pp_bills SET total_amount = ? WHERE id = ?", (new_total, int(bill_id)))
                    conn.execute("UPDATE pp_expenses SET total_amount = ? WHERE bill_id = ?", (new_total, int(bill_id)))

    def delete_expense(self, expense_id: int) -> None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT bill_id FROM pp_expenses WHERE id = ?", (int(expense_id),)
            ).fetchone()
            bill_id = row["bill_id"] if row else None
            conn.execute("DELETE FROM pp_expenses WHERE id = ?", (int(expense_id),))
            if bill_id is not None:
                bill = conn.execute("SELECT image_path FROM pp_bills WHERE id = ?", (bill_id,)).fetchone()
                conn.execute("DELETE FROM pp_bills WHERE id = ?", (bill_id,))
                if bill and bill["image_path"] and os.path.isfile(bill["image_path"]):
                    try:
                        os.remove(bill["image_path"])
                    except OSError:
                        pass

    def get_summary_stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            tot = conn.execute(
                "SELECT COALESCE(SUM(total_amount), 0) AS s, COUNT(*) AS c FROM pp_expenses"
            ).fetchone()
            bills = conn.execute("SELECT COUNT(*) AS c FROM pp_bills").fetchone()
            items = conn.execute("SELECT COUNT(*) AS c FROM pp_bill_items").fetchone()
            return {
                "total_spent": round(float(tot["s"]), 2),
                "expense_count": int(tot["c"]),
                "bill_count": int(bills["c"]),
                "item_count": int(items["c"]),
            }
