"""Ingest externally generated images (e.g. Digen.ai 50 free pts/day, ImageFX, etc.)
from data/00_inbox/<niche_key>/ into a standard pipeline batch folder + manifest.json + tracker.db.

Usage:
  .venv\\Scripts\\python.exe -m pipeline.ingest_inbox --niche b2b_cyber_podium --source-model "Digen AI"
"""
from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from pipeline.config_loader import load_niches, load_settings, resolve_path
from pipeline.generate import make_safe_filename
from pipeline.tracker import Tracker


def ingest_inbox(
    niche_key: str,
    inbox_dir: Path | None = None,
    batch_id: str | None = None,
    provider: str = "digen",
    source_model: str = "Digen AI",
) -> Path:
    settings = load_settings()
    niches = load_niches()
    if niche_key not in niches:
        raise ValueError(f"Unknown niche '{niche_key}'. Available: {list(niches.keys())}")

    niche = niches[niche_key]
    src_dir = inbox_dir or (resolve_path(settings["paths"]["inbox_dir"]) / niche_key)
    src_dir.mkdir(parents=True, exist_ok=True)

    images = sorted(
        p for p in src_dir.iterdir() if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )
    if not images:
        raise FileNotFoundError(
            f"No images found in {src_dir}. Drop your Digen.ai / external images there first."
        )

    batch_id = batch_id or datetime.now().strftime("%m%d")
    raw_dir = resolve_path(settings["paths"]["raw_dir"]) / f"{niche_key}_{provider}_{batch_id}"
    raw_dir.mkdir(parents=True, exist_ok=True)

    prompts = niche["series_prompts"]
    keywords = list(dict.fromkeys(niche["base_keywords"]))
    tracker = Tracker()
    manifest_items: List[Dict[str, Any]] = []

    for idx, src in enumerate(images, 1):
        tpl = prompts[(idx - 1) % len(prompts)]
        filename = make_safe_filename(niche["code"], batch_id[:4], idx, tpl["slug"])
        raw_name = Path(filename).with_suffix(src.suffix.lower()).name
        shutil.copy2(src, raw_dir / raw_name)

        full_prompt = f"{tpl['subject']}, {niche['style_anchor']}"[:500]
        record = {
            "filename": filename,
            "raw_file": raw_name,
            "niche_key": niche_key,
            "batch_id": f"{provider}_{batch_id}",
            "series_slug": tpl["slug"],
            "title": tpl["title"],
            "keywords": keywords,
            "adobe_category": int(niche["adobe_category"]),
            "aspect_ratio": niche.get("aspect_ratio", "16:9"),
            "prompt": full_prompt,
            "provider": provider,
            "model": source_model,
            "freepik_model_label": settings["freepik"]["default_model_label"],
            "seed": None,
        }
        manifest_items.append(record)
        tracker.upsert_asset(
            filename=filename,
            niche_key=niche_key,
            batch_id=record["batch_id"],
            series_slug=tpl["slug"],
            provider=provider,
            model=source_model,
            prompt=full_prompt,
            seed=None,
            title=record["title"],
            keywords=", ".join(keywords),
            adobe_category=record["adobe_category"],
            local_status="generated",
        )
        print(f"[ingest:{provider}] {idx}/{len(images)} {src.name} -> {raw_name}")

    manifest_path = raw_dir / "manifest.json"
    manifest_path.write_text(json.dumps({"items": manifest_items}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[ingest] Ready batch: {raw_dir} ({len(manifest_items)} files)")
    return raw_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest Digen.ai / external images into Photostok pipeline")
    parser.add_argument("--niche", required=True, help="Niche key from config/niches.yaml")
    parser.add_argument("--inbox-dir", default=None, help="Override inbox folder path")
    parser.add_argument("--batch-id", default=None)
    parser.add_argument("--provider", default="digen")
    parser.add_argument("--source-model", default="Digen AI")
    args = parser.parse_args()
    ingest_inbox(
        niche_key=args.niche,
        inbox_dir=Path(args.inbox_dir) if args.inbox_dir else None,
        batch_id=args.batch_id,
        provider=args.provider,
        source_model=args.source_model,
    )


if __name__ == "__main__":
    main()
