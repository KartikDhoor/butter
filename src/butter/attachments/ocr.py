"""Optional RapidOCR wrapper for images and scanned PDFs (Block 13C)."""

from __future__ import annotations

import importlib
import io
import threading
from collections.abc import Callable
from dataclasses import dataclass

_OCR_LOCK = threading.Lock()
_OCR_INSTANCE: object | None = None


@dataclass(frozen=True)
class OcrResult:
    """Result of running OCR on one image."""

    text: str
    line_confidences: tuple[float, ...] = ()
    mean_confidence: float = 0.0
    warnings: tuple[str, ...] = ()
    available: bool = True


def is_ocr_available() -> bool:
    """Return True if rapidocr and onnxruntime can be imported."""
    try:
        importlib.import_module("rapidocr")
        return True
    except ImportError:
        return False


def _preprocess_image_bytes(raw_bytes: bytes, *, max_side: int = 2048) -> bytes:
    """Downscale huge images and convert to grayscale when Pillow is available."""
    try:
        pil_image = importlib.import_module("PIL.Image")
    except ImportError:
        return raw_bytes

    try:
        with pil_image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            work = img.convert("L")
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
                work = work.resize(new_size)
            out = io.BytesIO()
            work.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return raw_bytes


def get_ocr_engine(on_progress: Callable[[str], None] | None = None) -> object | None:
    """Lazily initialize and return the singleton RapidOCR engine, or None if missing."""
    global _OCR_INSTANCE
    if _OCR_INSTANCE is not None:
        return _OCR_INSTANCE
    with _OCR_LOCK:
        if _OCR_INSTANCE is not None:
            return _OCR_INSTANCE
        try:
            mod = importlib.import_module("rapidocr")
        except ImportError:
            from butter.attachments.extras import (
                ensure_extra_installed,
                is_always_install_enabled,
            )

            if not is_always_install_enabled():
                return None
            ok, _ = ensure_extra_installed("ocr", on_progress=on_progress)
            if not ok:
                return None
            try:
                mod = importlib.import_module("rapidocr")
            except ImportError:
                return None
        rapid_cls = getattr(mod, "RapidOCR", None)
        if rapid_cls is None:
            return None
        if on_progress is not None:
            on_progress("loading OCR")
        import logging

        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _OCR_INSTANCE = rapid_cls()
        return _OCR_INSTANCE


def ocr_image_bytes(
    raw_bytes: bytes,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> OcrResult:
    """Run OCR on raw image bytes, returning text, line confidences, and warnings."""
    engine = get_ocr_engine(on_progress=on_progress)
    if engine is None:
        return OcrResult(
            text="",
            warnings=(
                "OCR is not installed. Install optional extra: pip install butter-agent[ocr]",
            ),
            available=False,
        )

    prepped = _preprocess_image_bytes(raw_bytes)
    try:
        raw_out = engine(prepped)  # type: ignore[operator]
    except Exception as exc:
        return OcrResult(
            text="",
            warnings=(f"OCR failed: {exc}",),
            available=True,
        )

    # RapidOCR returns (results_list, elapse) or an object with .txts/.scores
    lines: list[str] = []
    confs: list[float] = []
    items = raw_out[0] if isinstance(raw_out, tuple) and raw_out else raw_out
    if hasattr(items, "txts") and getattr(items, "txts", None):
        txts = list(getattr(items, "txts", ()))
        scores = list(getattr(items, "scores", ()) or ())
        for idx, txt in enumerate(txts):
            s = str(txt).strip()
            if s:
                lines.append(s)
                if idx < len(scores):
                    try:
                        confs.append(float(scores[idx]))
                    except (TypeError, ValueError):
                        pass
    elif isinstance(items, (list, tuple)):
        for row in items:
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                txt = str(row[1]).strip()
                if txt:
                    lines.append(txt)
                    if len(row) >= 3:
                        try:
                            confs.append(float(row[2]))
                        except (TypeError, ValueError):
                            pass

    mean_conf = (sum(confs) / len(confs)) if confs else (1.0 if lines else 0.0)
    warnings: list[str] = []
    if lines and confs and mean_conf < 0.65:
        warnings.append(
            f"Low OCR confidence ({mean_conf:.2f}); extracted text may contain errors."
        )
    if not lines:
        warnings.append("No text detected in image.")

    return OcrResult(
        text="\n".join(lines),
        line_confidences=tuple(confs),
        mean_confidence=mean_conf,
        warnings=tuple(warnings),
        available=True,
    )
