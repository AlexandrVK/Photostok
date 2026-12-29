"""Batch series generator via Cloudflare Workers AI (FLUX.1-schnell, Apache 2.0) or HF Serverless.

Includes --mock mode to generate synthetic test images for zero-cost pipeline dry-runs.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import requests
from PIL import Image, ImageDraw

from pipeline.config_loader import (
    load_env,
    load_niches,
    load_settings,
    load_stoplist,
    resolve_path,
)
from pipeline.tracker import Tracker


def check_prompt_compliance(prompt: str, stoplist: Dict[str, Any]) -> List[str]:
    low = prompt.lower()
    hits: List[str] = []
    for phrase in stoplist.get("banned_prompt_phrases", []):
        if phrase.lower() in low:
            hits.append(f"banned_prompt_phrase:{phrase}")
    for brand in stoplist.get("banned_ip_brands", []):
        if re.search(rf"\b{re.escape(brand.lower())}\b", low):
            hits.append(f"banned_ip_brand:{brand}")
    return hits


def _call_cloudflare(prompt: str, width: int, height: int, steps: int, timeout: int) -> bytes:
    account_id = os.getenv("CF_ACCOUNT_ID", "").strip()
    token = os.getenv("CF_API_TOKEN", "").strip()
    if not account_id or not token:
        raise RuntimeError("CF_ACCOUNT_ID / CF_API_TOKEN not set in .env")

    model = load_settings()["generation"]["cloudflare_model"]
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
    payload: Dict[str, Any] = {"prompt": prompt}
    if "flux-1-schnell" in model:
        # Cloudflare's FLUX.1-schnell schema uses `steps` (1..8) and rejects width/height/num_steps.
        payload["steps"] = max(1, min(int(steps), 8))
    elif "lucid-origin" in model:
        payload.update({"num_steps": max(1, min(int(steps), 40)), "width": width, "height": height, "guidance": 4.5})
    else:
        payload.update({"num_steps": steps, "width": width, "height": height})
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Cloudflare API error {resp.status_code}: {resp.text[:300]}")

    ctype = resp.headers.get("Content-Type", "")
    if "application/json" in ctype:
        data = resp.json()
        b64 = (data.get("result") or {}).get("image")
        if not b64:
            raise RuntimeError(f"Unexpected Cloudflare JSON response: {str(data)[:300]}")
        return base64.b64decode(b64)
    return resp.content


def _call_huggingface(prompt: str, width: int, height: int, steps: int, timeout: int) -> bytes:
    token = os.getenv("HF_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError("HF_API_TOKEN not set in .env")

    model = load_settings()["generation"]["hf_model"]
    url = f"https://router.huggingface.co/hf-inference/models/{model}"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={
            "inputs": prompt,
            "parameters": {"width": width, "height": height, "num_inference_steps": steps},
        },
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"HF API error {resp.status_code}: {resp.text[:300]}")
    return resp.content


def _generate_mock_png(niche_key: str, width: int, height: int, seed: int) -> bytes:
    """Create a realistic-contrast synthetic studio gradient + podium shape for dry-run QA tests."""
    rng = np.random.default_rng(seed)
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]

    if niche_key == "b2b_cyber_podium":
        r = 12 + 18 * x + 10 * (1 - y)
        g = 24 + 34 * x + 18 * (1 - y)
        b = 46 + 48 * x + 28 * (1 - y)
    elif niche_key == "spring_eco_podium":
        r = 210 + 22 * x - 18 * y
        g = 202 + 20 * x - 15 * y
        b = 186 + 16 * x - 20 * y
    else:
        r = 215 + 25 * np.sin(x * 3.14)
        g = 210 + 25 * np.cos(y * 3.14)
        b = 225 + 20 * np.sin((x + y) * 2.2)

    noise = rng.normal(0, 2.2, (height, width, 3))
    rb, gb, bb = np.broadcast_arrays(r, g, b)
    arr = np.clip(np.stack([rb, gb, bb], axis=-1) + noise, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)
    # Draw crisp geometric pedestal silhouette on one third to simulate textured subject + copy space
    if niche_key == "b2b_cyber_podium":
        draw.rectangle([width // 10, height // 2, width // 3, int(height * 0.85)], fill=(26, 36, 54), outline=(40, 190, 220), width=4)
    elif niche_key == "spring_eco_podium":
        draw.rectangle([int(width * 0.65), int(height * 0.52), int(width * 0.90), int(height * 0.88)], fill=(195, 182, 162), outline=(140, 155, 128), width=4)
    else:
        draw.ellipse([width // 12, int(height * 0.55), int(width * 0.48), int(height * 0.92)], fill=(185, 205, 220), outline=(240, 245, 250), width=4)

    from io import BytesIO
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_safe_filename(niche_code: str, batch_num: str, idx: int, slug: str) -> str:
    clean_slug = re.sub(r"[^a-z0-9_]", "", slug.lower())[:12]
    name = f"{niche_code}_{batch_num}_{idx:02d}_{clean_slug}.jpg"
    if len(name) > 30:
        name = f"{niche_code}_{batch_num}_{idx:02d}.jpg"
    return name


def generate_batch(
    niche_key: str,
    count: int = 5,
    provider: str = "cloudflare",
    batch_id: str | None = None,
    mock: bool = False,
) -> Path:
    load_env()
    settings = load_settings()
    stoplist = load_stoplist()
    niches = load_niches()

    if niche_key not in niches:
        raise ValueError(f"Unknown niche '{niche_key}'. Available: {list(niches.keys())}")

    niche = niches[niche_key]
    gen_cfg = settings["generation"]
    batch_id = batch_id or datetime.now().strftime("%m%d")
    raw_dir = resolve_path(settings["paths"]["raw_dir"]) / f"{niche_key}_{batch_id}"
    raw_dir.mkdir(parents=True, exist_ok=True)

    prompts = niche["series_prompts"]
    tracker = Tracker()
    manifest_items: List[Dict[str, Any]] = []

    for i in range(count):
        item = prompts[i % len(prompts)]
        variant_idx = (i // len(prompts)) + 1
        full_prompt = f"{item['subject']}, {niche['style_anchor']}"
        if variant_idx > 1:
            full_prompt += f", subtle camera angle variation {variant_idx}"

        hits = check_prompt_compliance(full_prompt, stoplist)
        if hits:
            raise ValueError(f"Compliance block before generation ({item['slug']}): {hits}")

        filename = make_safe_filename(niche["code"], batch_id[:4], i + 1, item["slug"])
        seed = random.randint(100000, 999999)
        w = int(gen_cfg["default_width"])
        h = int(gen_cfg["default_height"])
        steps = int(gen_cfg["default_steps"])
        timeout = int(gen_cfg["request_timeout_sec"])

        if mock:
            img_bytes = _generate_mock_png(niche_key, w, h, seed)
            used_provider = "mock"
            used_model = "mock-flux-1-schnell"
        elif provider == "cloudflare":
            img_bytes = _call_cloudflare(full_prompt, w, h, steps, timeout)
            used_provider = "cloudflare"
            used_model = gen_cfg["cloudflare_model"]
        elif provider == "huggingface":
            img_bytes = _call_huggingface(full_prompt, w, h, steps, timeout)
            used_provider = "huggingface"
            used_model = gen_cfg["hf_model"]
        else:
            raise ValueError(f"Unsupported provider: {provider}")

        raw_png = raw_dir / Path(filename).with_suffix(".png").name
        raw_png.write_bytes(img_bytes)

        keywords = list(dict.fromkeys(niche["base_keywords"]))
        record = {
            "filename": filename,
            "raw_file": raw_png.name,
            "niche_key": niche_key,
            "batch_id": batch_id,
            "series_slug": item["slug"],
            "title": item["title"],
            "keywords": keywords,
            "adobe_category": int(niche["adobe_category"]),
            "aspect_ratio": niche.get("aspect_ratio", "16:9"),
            "prompt": full_prompt[:500],
            "provider": used_provider,
            "model": used_model,
            "freepik_model_label": settings["freepik"]["default_model_label"],
            "seed": seed,
        }
        manifest_items.append(record)
        tracker.upsert_asset(
            filename=filename,
            niche_key=niche_key,
            batch_id=batch_id,
            series_slug=item["slug"],
            provider=used_provider,
            model=used_model,
            prompt=record["prompt"],
            seed=seed,
            title=record["title"],
            keywords=", ".join(keywords),
            adobe_category=record["adobe_category"],
            local_status="generated",
        )
        print(f"[generate] {i + 1}/{count} -> {raw_png.name} ({used_provider})")

    manifest_path = raw_dir / "manifest.json"
    manifest_path.write_text(json.dumps({"items": manifest_items}, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate commercial AI stock micro-series")
    parser.add_argument("--niche", required=True, help="Niche key from config/niches.yaml")
    parser.add_argument("--count", type=int, default=5, help="Number of images in series")
    parser.add_argument("--provider", default="cloudflare", choices=["cloudflare", "huggingface"])
    parser.add_argument("--batch-id", default=None)
    parser.add_argument("--mock", action="store_true", help="Generate local synthetic images for dry-run")
    args = parser.parse_args()
    manifest = generate_batch(args.niche, args.count, args.provider, args.batch_id, args.mock)
    print(f"Manifest saved: {manifest}")


if __name__ == "__main__":
    main()
