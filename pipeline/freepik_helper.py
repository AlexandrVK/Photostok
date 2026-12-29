"""Human-in-the-Loop (HITL) Playwright helper for Freepik Contributor.

Strictly follows platform rules:
- Never bypasses CAPTCHAs or anti-bot checks.
- Opens a visible persistent browser window so the user logs in, inspects assets,
  verifies the 'Created with AI' checkbox, and clicks final Submit manually.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from pipeline.config_loader import ROOT_DIR
from pipeline.validate import validate_folder


def launch_freepik_hitl(ready_dir: Path) -> None:
    passed, failed = validate_folder(ready_dir, platform="freepik", quarantine=False)
    if failed > 0 or passed == 0:
        raise RuntimeError(f"Freepik package QA failed ({passed} passed, {failed} failed).")

    jpegs = sorted(p for p in ready_dir.iterdir() if p.suffix.lower() == ".jpg")
    csv_path = ready_dir / "freepik_metadata.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"Missing {csv_path}. Run pipeline/metadata_csv.py --platform freepik first.")

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Install when ready for Freepik:\n"
            "  .venv\\Scripts\\pip.exe install playwright\n"
            "  .venv\\Scripts\\playwright.exe install chromium"
        ) from exc

    profile_dir = ROOT_DIR / ".playwright_profile" / "freepik"
    profile_dir.mkdir(parents=True, exist_ok=True)

    print("=== Freepik Human-in-the-Loop Assistant ===")
    print(f"Ready JPEGs ({len(jpegs)}): {ready_dir.resolve()}")
    print(f"Ready CSV:  {csv_path.resolve()}")
    print("Instructions:")
    print("  1. Log in to Freepik Contributor (solve any CAPTCHA yourself).")
    print("  2. Drag-and-drop the validated JPEGs above into the Upload tab.")
    print("  3. Import freepik_metadata.csv (semicolon `;` delimiter, includes `_ai_generated`).")
    print("  4. Confirm 'Created with artificial intelligence' and click Submit.")
    print("Close the browser window when finished.")

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            viewport={"width": 1366, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://contributor.freepik.com/dashboard", wait_until="domcontentloaded")
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
        finally:
            ctx.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Freepik Contributor in HITL mode for validated batch")
    parser.add_argument("--dir", required=True, help="Path to data/03_ready_freepik/<batch>")
    args = parser.parse_args()
    launch_freepik_hitl(Path(args.dir))


if __name__ == "__main__":
    main()
