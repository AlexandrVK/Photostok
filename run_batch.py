"""Single-command batch orchestrator for Photostok.

Examples:
  # 1) Generate via Cloudflare Workers AI + LAN GPU upscale (lan-render):
  .venv\\Scripts\\python.exe run_batch.py --niche b2b_cyber_podium --count 10 --provider cloudflare --upscale lan_render --sftp-dry-run

  # 2) Ingest images created in Digen.ai (50 free pts/day) dropped into data/00_inbox/<niche>/:
  .venv\\Scripts\\python.exe run_batch.py --niche b2b_cyber_podium --from-inbox --upscale lan_render --sftp-dry-run

  # 3) Zero-cost local dry-run on 3 synthetic images:
  .venv\\Scripts\\python.exe run_batch.py --niche b2b_cyber_podium --count 3 --mock --upscale pillow_fallback --sftp-dry-run
"""
from __future__ import annotations

import argparse
from pathlib import Path

from pipeline.generate import generate_batch
from pipeline.ingest_inbox import ingest_inbox
from pipeline.metadata_csv import generate_csv
from pipeline.prepare_image import prepare_batch
from pipeline.sftp_upload import upload_adobe_sftp
from pipeline.tracker import Tracker
from pipeline.upscale import upscale_folder
from pipeline.validate import validate_folder


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Photostok commercial AI stock batch pipeline")
    parser.add_argument("--niche", required=True, help="Niche key from config/niches.yaml")
    parser.add_argument("--count", type=int, default=5, help="Images to generate in series (10-15 for test batch)")
    parser.add_argument("--batch-id", default=None, help="Short batch ID (default: MMDD)")
    parser.add_argument("--provider", default="cloudflare", choices=["cloudflare", "huggingface"])
    parser.add_argument("--from-inbox", action="store_true", help="Ingest external/Digen.ai images from data/00_inbox/<niche>/")
    parser.add_argument("--source-model", default="Digen AI", help="Model label when using --from-inbox")
    parser.add_argument("--mock", action="store_true", help="Use synthetic local images for dry-run")
    parser.add_argument(
        "--upscale",
        default="lan_render",
        choices=["lan_render", "colab_manual", "pillow_fallback"],
        help="4x upscaling backend",
    )
    parser.add_argument("--sftp-dry-run", action="store_true", help="Run Adobe SFTP pre-flight check")
    parser.add_argument("--sftp-upload", action="store_true", help="Upload validated batch to Adobe Stock SFTP")
    args = parser.parse_args()

    if args.from_inbox:
        raw_dir = ingest_inbox(
            niche_key=args.niche,
            batch_id=args.batch_id,
            provider="digen",
            source_model=args.source_model,
        )
    else:
        manifest = generate_batch(
            niche_key=args.niche,
            count=args.count,
            provider=args.provider,
            batch_id=args.batch_id,
            mock=args.mock,
        )
        raw_dir = manifest.parent

    upscaled_dir = upscale_folder(raw_dir, backend=args.upscale, scale=4)
    if args.upscale == "colab_manual":
        print("\nPaused for manual Google Colab 4x upscale. Once files are in", upscaled_dir, "run:")
        print(f"  .venv\\Scripts\\python.exe -m pipeline.prepare_image --upscaled-dir {upscaled_dir}")
        return

    ready = prepare_batch(upscaled_dir, platforms=("adobe", "freepik"))

    adobe_dir: Path = ready["adobe"]
    freepik_dir: Path = ready["freepik"]

    generate_csv(adobe_dir, "adobe")
    generate_csv(freepik_dir, "freepik")

    a_ok, a_fail = validate_folder(adobe_dir, "adobe", quarantine=True)
    f_ok, f_fail = validate_folder(freepik_dir, "freepik", quarantine=True)

    # Re-generate CSVs if quarantine removed any failed images so CSV matches remaining JPEGs 1:1
    if a_fail > 0:
        generate_csv(adobe_dir, "adobe")
    if f_fail > 0:
        generate_csv(freepik_dir, "freepik")

    if args.sftp_upload and a_ok > 0:
        upload_adobe_sftp(adobe_dir, dry_run=False)
    elif args.sftp_dry_run and a_ok > 0:
        upload_adobe_sftp(adobe_dir, dry_run=True)

    print("\n=== Honest 5-Line Tracker Review ===")
    print(Tracker().five_line_review())


if __name__ == "__main__":
    main()
