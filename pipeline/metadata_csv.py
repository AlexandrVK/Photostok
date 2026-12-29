"""Generate UTF-8 metadata CSVs for Adobe Stock and Freepik from manifest.json."""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List

from pipeline.config_loader import load_settings, load_stoplist


def _sanitize_title(title: str, max_len: int, disallowed_chars: str) -> str:
    cleaned = "".join(" " if ch in disallowed_chars else ch for ch in title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len].rstrip()


def _filter_keywords(keywords: List[str], banned: set[str], max_count: int) -> List[str]:
    result: List[str] = []
    seen: set[str] = set()
    for kw in keywords:
        k = kw.strip().lower()
        if not k or k in seen:
            continue
        if any(re.search(rf"(?<![a-z0-9]){re.escape(b)}(?![a-z0-9])", k) for b in banned):
            continue
        seen.add(k)
        result.append(k)
        if len(result) >= max_count:
            break
    return result


def generate_csv(target_dir: Path, platform: str) -> Path:
    settings = load_settings()
    stoplist = load_stoplist()
    manifest_path = target_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"manifest.json not found in {target_dir}")

    manifest: Dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = manifest.get("items", [])

    disallowed = stoplist.get("disallowed_title_chars", "")
    banned = {w.lower() for w in stoplist.get("banned_metadata_words", []) + stoplist.get("banned_ip_brands", [])}

    if platform == "adobe":
        cfg = settings["adobe_stock"]
        csv_path = target_dir / "adobe_metadata.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, delimiter=cfg["csv_delimiter"], quoting=csv.QUOTE_MINIMAL)
            writer.writerow(["Filename", "Title", "Keywords", "Category", "Releases"])
            rows = 0
            for it in items:
                if not (target_dir / it["filename"]).exists():
                    continue
                title = _sanitize_title(it["title"], int(cfg["max_title_len"]), disallowed)
                kws = _filter_keywords(it["keywords"], banned, int(cfg["max_keywords"]))
                writer.writerow([it["filename"], title, ", ".join(kws), int(it["adobe_category"]), ""])
                rows += 1
        print(f"[csv:adobe] Wrote {rows} rows -> {csv_path}")
        return csv_path

    if platform == "freepik":
        cfg = settings["freepik"]
        csv_path = target_dir / "freepik_metadata.csv"
        ai_tag = cfg["required_ai_tag"]
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh, delimiter=cfg["csv_delimiter"], quoting=csv.QUOTE_ALL)
            writer.writerow(["File name", "Title", "Keywords", "Prompt", "Model"])
            rows = 0
            for it in items:
                if not (target_dir / it["filename"]).exists():
                    continue
                title = _sanitize_title(it["title"], int(cfg["max_title_len"]), disallowed)
                kws = _filter_keywords(it["keywords"], banned, 48)
                if ai_tag not in kws:
                    kws.insert(0, ai_tag)
                prompt = (it.get("prompt") or "")[: int(cfg["max_prompt_len"])].replace(";", ",")
                model_label = it.get("freepik_model_label") or cfg["default_model_label"]
                writer.writerow([it["filename"], title, ",".join(kws), prompt, model_label])
                rows += 1
        print(f"[csv:freepik] Wrote {rows} rows -> {csv_path}")
        return csv_path

    raise ValueError(f"Unsupported platform: {platform}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Adobe Stock or Freepik UTF-8 CSV")
    parser.add_argument("--dir", required=True, help="Prepared batch directory")
    parser.add_argument("--platform", required=True, choices=["adobe", "freepik"])
    args = parser.parse_args()
    generate_csv(Path(args.dir), args.platform)


if __name__ == "__main__":
    main()
