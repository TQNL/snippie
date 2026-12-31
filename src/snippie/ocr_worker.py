"""On-demand RapidOCR (PP-OCRv5 Latin) worker subprocess.

Runs strictly inside Snippie's dedicated ``ocr-venv`` (no PyQt6 dependency),
stays warm for a configurable inactivity window (~2.5 min), and auto-exits so
the main daemon carries 0 MB extra idle RAM.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import select
import signal
import sys
from typing import Any

DET_MODEL_NAME = "ch_PP-OCRv5_det_mobile.onnx"
REC_MODEL_NAME = "latin_PP-OCRv5_rec_mobile.onnx"
DEFAULT_IDLE_TIMEOUT = 150.0  # 2.5 minutes of inactivity


def _build_engine(models_dir: Path, offline_only: bool = True):
    from rapidocr import RapidOCR
    from rapidocr.utils.typings import EngineType, LangDet, LangRec, ModelType, OCRVersion

    params: dict[str, Any] = {
        "Global.use_det": True,
        "Global.use_cls": False,
        "Global.use_rec": True,
        "Global.log_level": "error",
        "Global.model_root_dir": str(models_dir),
        "EngineConfig.onnxruntime.intra_op_num_threads": 4,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Det.lang_type": LangDet.CH,
        "Det.model_type": ModelType.MOBILE,
        "Det.ocr_version": OCRVersion.PPOCRV5,
        "Det.limit_side_len": 960,
        "Det.limit_type": "max",
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Rec.lang_type": LangRec.LATIN,
        "Rec.model_type": ModelType.MOBILE,
        "Rec.ocr_version": OCRVersion.PPOCRV5,
    }
    det_path = models_dir / DET_MODEL_NAME
    rec_path = models_dir / REC_MODEL_NAME
    if offline_only:
        if not det_path.is_file() or not rec_path.is_file():
            raise FileNotFoundError(f"Pre-fetched PP-OCRv5 models missing in {models_dir}")
        params["Det.model_path"] = str(det_path)
        params["Rec.model_path"] = str(rec_path)
    return RapidOCR(params=params)


def preprocess_crop(img_bgr, pad: int = 12):
    """Prepare a HiDPI screen crop for PP-OCRv5: auto-invert dark mode & pad tight borders."""
    import cv2
    import numpy as np

    if img_bgr is None or img_bgr.size == 0:
        raise ValueError("Empty image")

    # Auto-invert dark-mode crops so white-on-dark becomes crisp dark-on-light
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    if float(np.median(gray)) < 127.0:
        img_bgr = cv2.bitwise_not(img_bgr)

    # Seamless border padding (~12 px) using perimeter median color so tight single-line
    # crops get breathing room without introducing harsh artificial box edges.
    if pad > 0:
        top = img_bgr[0, :, :]
        bot = img_bgr[-1, :, :]
        left = img_bgr[:, 0, :]
        right = img_bgr[:, -1, :]
        perimeter = np.concatenate((top, bot, left, right), axis=0)
        bg = tuple(int(round(v)) for v in np.median(perimeter, axis=0))
        img_bgr = cv2.copyMakeBorder(
            img_bgr,
            pad,
            pad,
            pad,
            pad,
            cv2.BORDER_CONSTANT,
            value=bg,
        )
    return img_bgr


def sort_boxes_reading_order(boxes: Any, texts: Any) -> str:
    """Sort OCR boxes top-to-bottom, left-to-right by grouping lines via vertical overlap."""
    if boxes is None or texts is None:
        return ""

    items: list[dict[str, float | str]] = []
    for box, raw_text in zip(boxes, texts):
        text = str(raw_text).strip()
        if not text:
            continue
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        h = max(1.0, y1 - y0)
        items.append({"x0": x0, "x1": x1, "y0": y0, "y1": y1, "h": h, "yc": 0.5 * (y0 + y1), "text": text})

    if not items:
        return ""

    items.sort(key=lambda it: (it["yc"], it["x0"]))

    # Group boxes into visual lines when vertical overlap >= 45% of the shorter box height
    lines: list[dict[str, Any]] = []
    for it in items:
        best_line = None
        best_ratio = 0.0
        for ln in lines:
            ov = min(ln["y1"], it["y1"]) - max(ln["y0"], it["y0"])
            if ov <= 0:
                continue
            ratio = ov / min(ln["h"], it["h"])
            if ratio >= 0.45 and ratio > best_ratio:
                best_ratio = ratio
                best_line = ln

        if best_line is None:
            lines.append(
                {
                    "items": [it],
                    "y0": it["y0"],
                    "y1": it["y1"],
                    "h": it["h"],
                    "yc": it["yc"],
                }
            )
        else:
            best_line["items"].append(it)
            n = len(best_line["items"])
            best_line["y0"] = ((best_line["y0"] * (n - 1)) + it["y0"]) / n
            best_line["y1"] = ((best_line["y1"] * (n - 1)) + it["y1"]) / n
            best_line["h"] = max(1.0, best_line["y1"] - best_line["y0"])
            best_line["yc"] = 0.5 * (best_line["y0"] + best_line["y1"])

    lines.sort(key=lambda ln: ln["yc"])

    out_lines: list[str] = []
    for ln in lines:
        row = sorted(ln["items"], key=lambda it: it["x0"])
        parts: list[str] = [str(row[0]["text"])]
        line_h = float(ln["h"])
        for prev, curr in zip(row, row[1:]):
            gap = float(curr["x0"]) - float(prev["x1"])
            # Preserve wide horizontal column gaps (tables) with a tab; normal spacing with a space
            sep = "\t" if gap > max(2.4 * line_h, 28.0) else " "
            parts.append(sep + str(curr["text"]))
        out_lines.append("".join(parts))

    return "\n".join(out_lines)


def _run_prefetch(models_dir: Path) -> int:
    import cv2
    import numpy as np

    models_dir.mkdir(parents=True, exist_ok=True)
    engine = _build_engine(models_dir, offline_only=False)

    # Synthesize a small readable image and explicitly exercise BOTH det and rec
    # so both ONNX models are downloaded, SHA-256 verified, and test-loaded.
    canvas = np.full((96, 360, 3), 255, dtype=np.uint8)
    cv2.putText(canvas, "Snippie OCR 123", (20, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 2, cv2.LINE_AA)

    engine(canvas, use_det=True, use_cls=False, use_rec=False)
    engine(canvas, use_det=False, use_cls=False, use_rec=True)
    res = engine(canvas, use_det=True, use_cls=False, use_rec=True)

    det_file = models_dir / DET_MODEL_NAME
    rec_file = models_dir / REC_MODEL_NAME
    if not det_file.is_file() or det_file.stat().st_size == 0:
        raise RuntimeError(f"Detection model not downloaded: {det_file}")
    if not rec_file.is_file() or rec_file.stat().st_size == 0:
        raise RuntimeError(f"Latin recognition model not downloaded: {rec_file}")

    sample_text = sort_boxes_reading_order(res.boxes, res.txts) if res is not None else ""
    print(json.dumps({"ok": True, "det": det_file.name, "rec": rec_file.name, "sample": sample_text}), flush=True)
    return 0


def _run_server(models_dir: Path, idle_timeout: float) -> int:
    import cv2

    # Keep stdout strictly reserved for JSON protocol lines; silence noisy third-party logs
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))

    engine = None
    fd = sys.stdin.fileno()

    while True:
        ready, _, _ = select.select([fd], [], [], max(0.5, idle_timeout))
        if not ready:
            # Inactivity timeout reached — exit cleanly to free all worker RAM
            break

        raw_line = sys.stdin.readline()
        if not raw_line:
            break
        raw_line = raw_line.strip()
        if not raw_line:
            continue

        req_id = 0
        try:
            req = json.loads(raw_line)
            req_id = int(req.get("id", 0))
            if req.get("cmd") == "quit":
                break
            img_path = str(req.get("image", ""))
            if not img_path or not os.path.isfile(img_path):
                raise FileNotFoundError(f"Image not found: {img_path}")

            if engine is None:
                engine = _build_engine(models_dir, offline_only=True)

            img_bgr = cv2.imread(img_path, cv2.IMREAD_COLOR)
            if img_bgr is None:
                raise ValueError("Failed to decode crop image")

            prepared = preprocess_crop(img_bgr, pad=12)
            res = engine(prepared, use_det=True, use_cls=False, use_rec=True)
            boxes = getattr(res, "boxes", None)
            txts = getattr(res, "txts", None)
            text = sort_boxes_reading_order(boxes, txts) if res is not None else ""
            reply = {"id": req_id, "ok": True, "text": text}
        except Exception as exc:
            reply = {"id": req_id, "ok": False, "error": str(exc)}

        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snippie-ocr-worker")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prefetch", metavar="MODELS_DIR", help="Download and verify PP-OCRv5 Latin models.")
    group.add_argument("--serve", metavar="MODELS_DIR", help="Run warm JSON-lines OCR server.")
    parser.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT, help="Inactivity exit timeout in seconds.")
    args = parser.parse_args(argv)

    if args.prefetch:
        return _run_prefetch(Path(args.prefetch))
    return _run_server(Path(args.serve), idle_timeout=args.idle_timeout)


if __name__ == "__main__":
    raise SystemExit(main())
