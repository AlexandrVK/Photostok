"""Strict technical, visual QA, and IP compliance validator for Adobe Stock & Freepik."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
from PIL import Image, ImageCms

from pipeline.config_loader import (
    load_niches,
    load_settings,
    load_stoplist,
    resolve_path,
)
from pipeline.tracker import Tracker

FILENAME_RE = re.compile(r"^[A-Za-z0-9_-]+\.jpg$")


def _laplacian_variance(gray: np.ndarray) -> float:
    """Pure NumPy 2D discrete Laplacian variance (no OpenCV dependency needed)."""
    g = gray.astype(np.float32)
    lap = (
        -4.0 * g[1:-1, 1:-1]
        + g[:-2, 1:-1]
        + g[2:, 1:-1]
        + g[1:-1, :-2]
        + g[1:-1, 2:]
    )
    return float(lap.var())


def _visual_qa(im: Image.Image, min_sharpness: float, qa_cfg: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    # Downsample to max 1024px wide for fast deterministic QA metrics
    thumb = im.copy()
    thumb.thumbnail((1024, 1024), Image.Resampling.BILINEAR)
    gray = np.asarray(thumb.convert("L"), dtype=np.uint8)

    sharpness = _laplacian_variance(gray)
    if sharpness < min_sharpness:
        errors.append(f"too_blurry(laplacian={sharpness:.1f}<{min_sharpness})")

    white_ratio = float((gray >= 253).mean())
    black_ratio = float((gray <= 2).mean())
    if white_ratio > float(qa_cfg["max_clipped_white_ratio"]):
        errors.append(f"blown_highlights({white_ratio:.2%})")
    if black_ratio > float(qa_cfg["max_clipped_black_ratio"]):
        errors.append(f"crushed_blacks({black_ratio:.2%})")

    dyn_range = float(np.percentile(gray, 98) - np.percentile(gray, 2))
    if dyn_range < float(qa_cfg["min_dynamic_range"]):
        errors.append(f"flat_dynamic_range({dyn_range:.1f})")

    return errors


def _check_metadata_compliance(
    item: Dict[str, Any],
    platform: str,
    settings: Dict[str, Any],
    stoplist: Dict[str, Any],
) -> List[str]:
    errors: List[str] = []
    title: str = item.get("title", "")
    keywords: List[str] = item.get("keywords", [])
    prompt: str = item.get("prompt", "")

    max_title = int(settings["adobe_stock" if platform == "adobe" else "freepik"]["max_title_len"])
    if not title or len(title) > max_title:
        errors.append(f"title_len({len(title)}/{max_title})")

    disallowed = set(stoplist.get("disallowed_title_chars", ""))
    bad_chars = [ch for ch in title if ch in disallowed]
    if bad_chars:
        errors.append(f"disallowed_title_chars({''.join(sorted(set(bad_chars)))})")

    banned_words = [w.lower() for w in stoplist.get("banned_metadata_words", [])]
    banned_brands = [b.lower() for b in stoplist.get("banned_ip_brands", [])]

    def _scan_text(field: str, text: str) -> None:
        low = text.lower()
        for w in banned_words + banned_brands:
            if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", low):
                errors.append(f"stoplist_{field}:{w}")

    _scan_text("title", title)
    for kw in keywords:
        if platform == "freepik" and kw == settings["freepik"]["required_ai_tag"]:
            continue
        _scan_text("keyword", kw)
    _scan_text("prompt", prompt)

    if platform == "adobe":
        min_kw = int(settings["adobe_stock"]["min_keywords"])
        max_kw = int(settings["adobe_stock"]["max_keywords"])
        if not (min_kw <= len(keywords) <= max_kw):
            errors.append(f"adobe_keywords_count({len(keywords)} not in {min_kw}..{max_kw})")
        cat = item.get("adobe_category")
        if not isinstance(cat, int) or not (1 <= cat <= 21):
            errors.append(f"invalid_adobe_category({cat})")
    else:
        if len(prompt) > int(settings["freepik"]["max_prompt_len"]):
            errors.append(f"freepik_prompt_too_long({len(prompt)})")

    return errors


def validate_file(
    img_path: Path,
    item: Dict[str, Any],
    platform: str,
    settings: Dict[str, Any],
    stoplist: Dict[str, Any],
    niches: Dict[str, Any],
) -> List[str]:
    errors: List[str] = []
    fname = img_path.name

    # Filename rules (strict Adobe limit applies to both so filenames stay synchronized)
    max_fn = int(settings["adobe_stock"]["max_filename_len"])
    if len(fname) > max_fn:
        errors.append(f"filename_too_long({len(fname)}>{max_fn})")
    if not FILENAME_RE.match(fname):
        errors.append("filename_invalid_chars_or_ext")

    size_mb = img_path.stat().st_size / (1024 * 1024)
    if platform == "adobe":
        max_mb = float(settings["adobe_stock"]["max_file_size_mb"])
        if size_mb > max_mb:
            errors.append(f"file_too_large({size_mb:.2f}MB>{max_mb}MB)")
    else:
        min_mb = float(settings["freepik"]["min_file_size_mb"])
        max_mb = float(settings["freepik"]["max_file_size_mb"])
        if size_mb < min_mb:
            errors.append(f"freepik_file_too_small({size_mb:.2f}MB<{min_mb}MB)")
        if size_mb > max_mb:
            errors.append(f"freepik_file_too_large({size_mb:.2f}MB>{max_mb}MB)")

    with Image.open(img_path) as im:
        if im.format != "JPEG":
            errors.append(f"not_jpeg({im.format})")
        if im.mode != "RGB":
            errors.append(f"not_rgb({im.mode})")
        icc = im.info.get("icc_profile", b"")
        is_srgb = False
        if icc:
            try:
                prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
                desc = (ImageCms.getProfileDescription(prof) or "").lower()
                is_srgb = "srgb" in desc
            except Exception:
                is_srgb = b"sRGB" in icc
        if not is_srgb:
            errors.append("missing_srgb_icc_profile")

        w, h = im.size
        mp = (w * h) / 1_000_000.0
        cfg = settings["adobe_stock" if platform == "adobe" else "freepik"]
        if mp < float(cfg["min_mp"]):
            errors.append(f"low_megapixels({mp:.2f}MP<{cfg['min_mp']}MP)")
        if platform == "adobe" and mp > float(cfg["max_mp"]):
            errors.append(f"high_megapixels({mp:.2f}MP>{cfg['max_mp']}MP)")
        if platform == "freepik":
            if min(w, h) < int(cfg["min_short_side_px"]):
                errors.append(f"short_side_too_small({min(w, h)}<{cfg['min_short_side_px']})")
            if max(w, h) > int(cfg["max_long_side_px"]):
                errors.append(f"long_side_too_large({max(w, h)}>{cfg['max_long_side_px']})")

        niche_cfg = niches.get(item.get("niche_key", ""), {})
        min_sharp = float(niche_cfg.get("min_sharpness", settings["qa"]["default_min_sharpness"]))
        errors.extend(_visual_qa(im, min_sharp, settings["qa"]))

    errors.extend(_check_metadata_compliance(item, platform, settings, stoplist))
    return errors


def validate_folder(target_dir: Path, platform: str, quarantine: bool = False) -> Tuple[int, int]:
    settings = load_settings()
    stoplist = load_stoplist()
    niches = load_niches()
    tracker = Tracker()

    manifest_path = target_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"manifest.json not found in {target_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items_by_name = {it["filename"]: it for it in manifest.get("items", [])}
    rejected_dir = resolve_path(settings["paths"]["rejected_dir"]) / f"{platform}_{target_dir.name}"

    items_list = list(items_by_name.items())

    def _check_one(pair: Tuple[str, Dict[str, Any]]) -> Tuple[str, Path, bool, List[str]]:
        fname, item = pair
        img_path = target_dir / fname
        if not img_path.exists():
            return fname, img_path, False, ["file_missing"]
        errs = validate_file(img_path, item, platform, settings, stoplist, niches)
        return fname, img_path, True, errs

    max_workers = min(4, max(1, os.cpu_count() or 2), max(1, len(items_list)))
    if max_workers > 1 and len(items_list) > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            results = list(ex.map(_check_one, items_list))
    else:
        results = [_check_one(p) for p in items_list]

    passed = 0
    failed = 0
    for fname, img_path, exists, errs in results:
        if not exists:
            print(f"[validate:{platform}] FAIL {fname}: file_missing")
            failed += 1
            continue

        if errs:
            failed += 1
            reason = "; ".join(errs)
            print(f"[validate:{platform}] FAIL {fname}: {reason}")
            tracker.set_local_status(fname, "rejected_local", reason)
            if quarantine:
                rejected_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(img_path), str(rejected_dir / fname))
        else:
            passed += 1
            tracker.set_local_status(fname, "validated")
            print(f"[validate:{platform}] PASS {fname}")

    print(f"[validate:{platform}] Summary: {passed} passed, {failed} failed")
    return passed, failed


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate prepared stock images & metadata")
    parser.add_argument("--dir", required=True, help="Path to data/03_ready_adobe/<batch> or 03_ready_freepik/<batch>")
    parser.add_argument("--platform", required=True, choices=["adobe", "freepik"])
    parser.add_argument("--quarantine", action="store_true", help="Move failed images to data/rejected_local/")
    args = parser.parse_args()
    passed, failed = validate_folder(Path(args.dir), args.platform, args.quarantine)
    if failed > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
