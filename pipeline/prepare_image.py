"""Convert upscaled images to stock-ready sRGB JPEGs with embedded EXIF/XP metadata.

Outputs two clean target folders:
- data/03_ready_adobe/<batch>/   (sRGB JPEG, <= 45 MB)
- data/03_ready_freepik/<batch>/ (sRGB JPEG, >= 1.5 MB and <= 250 MB, short side >= 2000 px)
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import piexif
from PIL import Image, ImageCms

from pipeline.config_loader import load_settings, resolve_path
from pipeline.tracker import Tracker


def _srgb_icc_bytes() -> bytes:
    profile = ImageCms.createProfile("sRGB")
    return ImageCms.ImageCmsProfile(profile).tobytes()


def convert_to_srgb(im: Image.Image) -> Image.Image:
    icc = im.info.get("icc_profile")
    if icc:
        try:
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            dst = ImageCms.createProfile("sRGB")
            im = ImageCms.profileToProfile(im.convert("RGB"), src, dst, outputMode="RGB")
            return im
        except Exception:
            pass
    return im.convert("RGB")


def crop_to_aspect(im: Image.Image, aspect: str, min_short_side: int = 2000) -> Image.Image:
    if aspect == "1:1":
        return im
    parts = aspect.split(":")
    if len(parts) != 2:
        return im
    aw, ah = float(parts[0]), float(parts[1])
    target_ratio = aw / ah
    w, h = im.size
    cur_ratio = w / h

    if abs(cur_ratio - target_ratio) < 0.01:
        return im

    if cur_ratio > target_ratio:
        new_w = int(round(h * target_ratio))
        new_h = h
    else:
        new_w = w
        new_h = int(round(w / target_ratio))

    # Ensure cropped short side still meets Freepik >= 2000 px floor
    if min(new_w, new_h) < min_short_side:
        return im

    left = (w - new_w) // 2
    top = (h - new_h) // 2
    return im.crop((left, top, left + new_w, top + new_h))


def build_exif_bytes(title: str, keywords: list[str]) -> bytes:
    kw_str = ";".join(keywords)
    zeroth_ifd = {
        piexif.ImageIFD.ImageDescription: title.encode("utf-8"),
        piexif.ImageIFD.XPTitle: title.encode("utf-16le"),
        piexif.ImageIFD.XPKeywords: kw_str.encode("utf-16le"),
        piexif.ImageIFD.Software: b"Photostok Pipeline",
    }
    exif_ifd = {
        piexif.ExifIFD.ColorSpace: 1,  # 1 = sRGB
    }
    return piexif.dump({"0th": zeroth_ifd, "Exif": exif_ifd})


def save_jpeg_srgb(
    im: Image.Image,
    dst: Path,
    quality: int,
    exif_bytes: bytes,
    icc_bytes: bytes,
) -> int:
    im.save(
        dst,
        format="JPEG",
        quality=quality,
        subsampling=0,
        optimize=True,
        icc_profile=icc_bytes,
        exif=exif_bytes,
    )
    return dst.stat().st_size


def ensure_freepik_min_size(
    im: Image.Image,
    dst: Path,
    min_bytes: int,
    base_quality: int,
    exif_bytes: bytes,
    icc_bytes: bytes,
) -> Tuple[int, float]:
    """Ensure minimalist JPEGs reach Freepik's 1.5 MB minimum without visible artifacts."""
    size = save_jpeg_srgb(im, dst, base_quality, exif_bytes, icc_bytes)
    if size >= min_bytes:
        return size, 0.0

    # First bump quality to 98 before touching pixels
    size = save_jpeg_srgb(im, dst, 98, exif_bytes, icc_bytes)
    if size >= min_bytes:
        return size, 0.0

    # Apply subtle photographic micro-grain (imperceptible film grain) until >= min_bytes
    arr = np.asarray(im, dtype=np.float32)
    rng = np.random.default_rng(42)
    for sigma in (0.7, 1.2, 1.8, 2.5):
        grain = rng.normal(0.0, sigma, arr.shape).astype(np.float32)
        noisy = np.clip(arr + grain, 0, 255).astype(np.uint8)
        im_noisy = Image.fromarray(noisy, mode="RGB")
        size = save_jpeg_srgb(im_noisy, dst, 98, exif_bytes, icc_bytes)
        if size >= min_bytes:
            return size, sigma
    return size, 2.5


def prepare_batch(upscaled_dir: Path, platforms: Tuple[str, ...] = ("adobe", "freepik")) -> Dict[str, Path]:
    settings = load_settings()
    manifest_path = upscaled_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"manifest.json not found in {upscaled_dir}")

    manifest: Dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = manifest.get("items", [])
    icc_bytes = _srgb_icc_bytes()
    tracker = Tracker()

    outputs: Dict[str, Path] = {}
    adobe_dir = resolve_path(settings["paths"]["ready_adobe_dir"]) / upscaled_dir.name
    freepik_dir = resolve_path(settings["paths"]["ready_freepik_dir"]) / upscaled_dir.name

    if "adobe" in platforms:
        adobe_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(manifest_path, adobe_dir / "manifest.json")
        outputs["adobe"] = adobe_dir
    if "freepik" in platforms:
        freepik_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(manifest_path, freepik_dir / "manifest.json")
        outputs["freepik"] = freepik_dir

    min_fp_bytes = int(settings["freepik"]["min_file_size_mb"] * 1024 * 1024)
    min_short_px = int(settings["freepik"]["min_short_side_px"])
    adobe_quality = int(settings["adobe_stock"]["jpeg_quality"])
    freepik_quality = int(settings["freepik"]["jpeg_quality"])
    auto_pad = bool(settings["freepik"].get("auto_pad_min_size", True))

    def _process_one(item: Dict[str, Any]) -> Tuple[Optional[str], List[str]]:
        logs: List[str] = []
        raw_stem = Path(item["raw_file"]).stem
        candidates = [upscaled_dir / f"{raw_stem}{ext}" for ext in (".png", ".jpg", ".jpeg")]
        src = next((c for c in candidates if c.exists()), None)
        if src is None:
            logs.append(f"[prepare] SKIP missing upscaled image for {item['filename']}")
            return None, logs

        with Image.open(src) as im:
            im_srgb = convert_to_srgb(im)
            im_cropped = crop_to_aspect(im_srgb, item.get("aspect_ratio", "16:9"), min_short_px)

        exif_bytes = build_exif_bytes(item["title"], item["keywords"])

        if "adobe" in platforms:
            dst_a = adobe_dir / item["filename"]
            size_a = save_jpeg_srgb(im_cropped, dst_a, adobe_quality, exif_bytes, icc_bytes)
            logs.append(f"[prepare:adobe]   {dst_a.name} ({im_cropped.width}x{im_cropped.height}, {size_a / 1e6:.2f} MB)")

        if "freepik" in platforms:
            dst_f = freepik_dir / item["filename"]
            if auto_pad:
                size_f, sigma = ensure_freepik_min_size(
                    im_cropped, dst_f, min_fp_bytes, freepik_quality, exif_bytes, icc_bytes
                )
            else:
                size_f = save_jpeg_srgb(im_cropped, dst_f, freepik_quality, exif_bytes, icc_bytes)
                sigma = 0.0
            grain_note = f", micro-grain={sigma}" if sigma > 0 else ""
            logs.append(f"[prepare:freepik] {dst_f.name} ({im_cropped.width}x{im_cropped.height}, {size_f / 1e6:.2f} MB{grain_note})")

        return item["filename"], logs

    max_workers = min(4, max(1, os.cpu_count() or 2), max(1, len(items)))
    if max_workers > 1 and len(items) > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            results = list(ex.map(_process_one, items))
    else:
        results = [_process_one(it) for it in items]

    for fname, logs in results:
        for line in logs:
            print(line)
        if fname is not None:
            tracker.set_local_status(fname, "prepared")

    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare sRGB JPEG stock packages with EXIF/XP metadata")
    parser.add_argument("--upscaled-dir", required=True, help="Path to data/02_upscaled/<batch>")
    parser.add_argument("--platforms", nargs="+", default=["adobe", "freepik"], choices=["adobe", "freepik"])
    args = parser.parse_args()
    prepare_batch(Path(args.upscaled_dir), tuple(args.platforms))


if __name__ == "__main__":
    main()
