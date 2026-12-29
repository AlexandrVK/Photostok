"""Automated SFTP uploader for Adobe Stock (paramiko) with pre-upload QA verification."""
from __future__ import annotations

import argparse
import os
import time
from pathlib import Path
from typing import List

import paramiko

from pipeline.config_loader import load_env, load_settings
from pipeline.tracker import Tracker
from pipeline.validate import validate_folder


def upload_adobe_sftp(ready_dir: Path, dry_run: bool = False, retries: int = 3) -> int:
    load_env()
    settings = load_settings()

    # Always enforce strict QA before touching SFTP
    passed, failed = validate_folder(ready_dir, platform="adobe", quarantine=False)
    if failed > 0 or passed == 0:
        raise RuntimeError(f"SFTP upload blocked: QA failed ({passed} passed, {failed} failed).")

    jpegs: List[Path] = sorted(p for p in ready_dir.iterdir() if p.suffix.lower() == ".jpg")
    if not jpegs:
        raise FileNotFoundError(f"No .jpg files found in {ready_dir}")

    host = os.getenv("ADOBE_SFTP_HOST") or settings["adobe_stock"]["sftp_host"]
    port = int(os.getenv("ADOBE_SFTP_PORT") or settings["adobe_stock"]["sftp_port"])
    user = os.getenv("ADOBE_SFTP_USER", "").strip()
    password = os.getenv("ADOBE_SFTP_PASSWORD", "").strip()

    if dry_run:
        print(f"[sftp:dry-run] Would upload {len(jpegs)} files to {host}:{port}:")
        for f in jpegs:
            print(f"  - {f.name} ({f.stat().st_size / 1e6:.2f} MB)")
        csv_file = ready_dir / "adobe_metadata.csv"
        if csv_file.exists():
            print(f"[sftp:dry-run] Next step in Adobe Contributor UI: Upload CSV -> {csv_file}")
            print("[sftp:dry-run] Remember: check 'Created using generative AI tools' before clicking Submit.")
        return len(jpegs)

    if not user or not password:
        raise RuntimeError("ADOBE_SFTP_USER / ADOBE_SFTP_PASSWORD not set in .env")

    tracker = Tracker()
    transport = paramiko.Transport((host, port))
    uploaded = 0
    try:
        transport.connect(username=user, password=password)
        sftp = paramiko.SFTPClient.from_transport(transport)
        assert sftp is not None
        try:
            for idx, jpg in enumerate(jpegs, 1):
                for attempt in range(1, retries + 1):
                    try:
                        sftp.put(str(jpg), jpg.name)
                        remote_stat = sftp.stat(jpg.name)
                        if remote_stat.st_size != jpg.stat().st_size:
                            raise IOError("Size mismatch after SFTP upload")
                        tracker.record_submission(jpg.name, "adobe", "uploaded")
                        uploaded += 1
                        print(f"[sftp] {idx}/{len(jpegs)} uploaded -> {jpg.name}")
                        break
                    except Exception as exc:
                        if attempt == retries:
                            raise
                        print(f"[sftp] retry {attempt}/{retries} for {jpg.name}: {exc}")
                        time.sleep(2 * attempt)
        finally:
            sftp.close()
    finally:
        transport.close()

    print(
        f"[sftp] Done: {uploaded}/{len(jpegs)} files uploaded.\n"
        f"Next manual step in Adobe Stock Contributor:\n"
        f"  1. Open 'Uploaded Files' -> Upload CSV: {ready_dir / 'adobe_metadata.csv'}\n"
        f"  2. Visually inspect thumbnails, tick 'Created using generative AI tools', and click Submit."
    )
    return uploaded


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload validated JPEG batch to Adobe Stock via SFTP")
    parser.add_argument("--dir", required=True, help="Path to data/03_ready_adobe/<batch>")
    parser.add_argument("--dry-run", action="store_true", help="Validate and list files without connecting")
    args = parser.parse_args()
    upload_adobe_sftp(Path(args.dir), dry_run=args.dry_run)


if __name__ == "__main__":
    main()
