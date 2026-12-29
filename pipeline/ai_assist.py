"""Opt-in Free LLM / Vision assistant for Photostok (zero Gemini Pro tokens).

Only runs when explicitly invoked by the user. Uses pipeline/free_llm.py
(AnyModel am/free -> Groq -> NVIDIA NIM -> OpenRouter :free).

Commands:
  1) Vision QA screen on raw folder (detects garbled text, logos, broken geometry before upscaling):
     .venv\\Scripts\\python.exe -m pipeline.ai_assist vision-qa --dir data/01_raw/<batch>

  2) Vision SEO enrichment for manifest.json (writes unique Adobe/Freepik Title & Keywords per image):
     .venv\\Scripts\\python.exe -m pipeline.ai_assist seo --dir data/01_raw/<batch>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict

from pipeline.config_loader import load_stoplist
from pipeline.free_llm import FreeLLMCascade
from pipeline.metadata_csv import _filter_keywords, _sanitize_title


def cmd_vision_qa(batch_dir: Path) -> None:
    cascade = FreeLLMCascade(strict_free_only=True)
    images = sorted(
        p for p in batch_dir.iterdir() if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg"}
    )
    if not images:
        raise FileNotFoundError(f"No images found in {batch_dir}")

    sys_prompt = (
        "You are a strict Adobe Stock & Freepik commercial QA moderator. "
        "Reply ONLY with valid JSON: "
        '{"pass": true/false, "issues": ["..."], "copy_space_ok": true/false}. '
        "Reject if you see readable garbled text, logos, brand products, watermarks, "
        "deformed hands/faces, or obvious AI artifacts."
    )
    for img in images:
        data, provider, model = cascade.vision_json(
            img,
            sys_prompt,
            "Inspect this image for commercial stock submission.",
        )
        verdict = "PASS" if data.get("pass") else "REJECT"
        print(f"[vision-qa:{provider}/{model}] {verdict} {img.name} -> {data}")


def cmd_seo_enrich(batch_dir: Path) -> None:
    manifest_path = batch_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"manifest.json not found in {batch_dir}")

    stoplist = load_stoplist()
    disallowed = stoplist.get("disallowed_title_chars", "")
    banned = {w.lower() for w in stoplist.get("banned_metadata_words", []) + stoplist.get("banned_ip_brands", [])}

    manifest: Dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    cascade = FreeLLMCascade(strict_free_only=True)

    sys_prompt = (
        "You are an expert Adobe Stock SEO metadata writer. "
        "Return ONLY valid JSON: {\"title\": \"...\", \"keywords\": [\"...\"]}. "
        "Rules: title <= 68 chars, English, NO commas or special symbols, NO words like AI/flux/midjourney/4k/vector. "
        "Provide 35-45 single/two-word English keywords sorted by descending relevance, no brand names."
    )

    updated = 0
    for item in manifest.get("items", []):
        img_path = batch_dir / item["raw_file"]
        if not img_path.exists():
            continue
        data, provider, model = cascade.vision_json(
            img_path,
            sys_prompt,
            f"Write unique commercial stock Title and Keywords for this image (niche: {item['niche_key']}).",
        )
        raw_title = str(data.get("title") or item["title"])
        raw_kws = data.get("keywords") or item["keywords"]
        if isinstance(raw_kws, str):
            raw_kws = [k.strip() for k in raw_kws.split(",")]

        clean_title = _sanitize_title(raw_title, 70, disallowed)
        clean_kws = _filter_keywords(list(raw_kws), banned, 45)
        if len(clean_kws) >= 20 and clean_title:
            item["title"] = clean_title
            item["keywords"] = clean_kws
            updated += 1
            print(f"[seo:{provider}/{model}] {item['filename']} -> '{clean_title}' ({len(clean_kws)} kws)")

    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[seo] Enriched {updated} items in {manifest_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Opt-in Free LLM/Vision helper for Photostok")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_qa = sub.add_parser("vision-qa", help="Screen raw images for AI artifacts/text/logos via free Vision VL")
    p_qa.add_argument("--dir", required=True, help="Batch folder (e.g. data/01_raw/<batch>)")

    p_seo = sub.add_parser("seo", help="Enrich manifest.json with unique Vision-generated Title & Keywords")
    p_seo.add_argument("--dir", required=True, help="Batch folder containing manifest.json")

    args = parser.parse_args()
    if args.cmd == "vision-qa":
        cmd_vision_qa(Path(args.dir))
    elif args.cmd == "seo":
        cmd_seo_enrich(Path(args.dir))


if __name__ == "__main__":
    main()
