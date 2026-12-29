"""4x Upscaler wrapper supporting:
1. `lan_render`: offloads Real-ESRGAN 4x Python job to GPU worker(s) via AlexandrVK/lan-render
   (automatic LAN UDP discovery & failover).
2. `colab_manual`: instructs user to run notebooks/colab_upscale.ipynb on free Colab T4 GPU.
3. `pillow_fallback`: local Lanczos 4x (for soft gradient dry-runs or testing without GPU).
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from typing import List

from PIL import Image

from pipeline.config_loader import load_env, load_settings, resolve_path

LAN_WORKER_SCRIPT = '''
import subprocess
import sys
from pathlib import Path
from PIL import Image

in_path = Path(sys.argv[1])
out_path = Path(sys.argv[2])
scale = int(sys.argv[3]) if len(sys.argv) > 3 else 4

# 1. Prefer realesrgan-ncnn-vulkan (works on AMD/NVIDIA/Intel GPUs via Vulkan, no PyTorch needed)
vulkan_dir = Path.home() / ".lan_render_tools" / "realesrgan"
vulkan_exe = vulkan_dir / "realesrgan-ncnn-vulkan.exe"
if vulkan_exe.exists():
    cmd = [
        str(vulkan_exe),
        "-i", str(in_path),
        "-o", str(out_path),
        "-n", "realesrgan-x4plus",
        "-s", str(scale),
        "-f", "png",
    ]
    proc = subprocess.run(cmd, cwd=str(vulkan_dir), capture_output=True, text=True)
    if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0:
        sys.exit(0)

# 2. Fallback to Python PyTorch Real-ESRGAN if installed
try:
    import cv2
    from basicsr.archs.rrdbnet_arch import RRDBNet
    from realesrgan import RealESRGANer

    model = RRDBNet(num_in_ch=3, num_out_ch=3, num_feat=64, num_block=23, num_grow_ch=32, scale=4)
    upsampler = RealESRGANer(
        scale=4,
        model_path="weights/RealESRGAN_x4plus.pth",
        model=model,
        tile=512,
        tile_pad=10,
        pre_pad=0,
        half=True,
    )
    img = cv2.imread(str(in_path), cv2.IMREAD_UNCHANGED)
    output, _ = upsampler.enhance(img, outscale=scale)
    cv2.imwrite(str(out_path), output)
except Exception:
    # 3. Last-resort fallback: Pillow Lanczos
    with Image.open(in_path) as im:
        im = im.convert("RGB")
        im = im.resize((im.width * scale, im.height * scale), Image.Resampling.LANCZOS)
        im.save(out_path, format="PNG")
'''


def _upscale_pillow(src: Path, dst: Path, scale: int) -> None:
    with Image.open(src) as im:
        im = im.convert("RGB")
        up = im.resize((im.width * scale, im.height * scale), Image.Resampling.LANCZOS)
        up.save(dst, format="PNG")


def upscale_folder(batch_folder: Path, backend: str = "lan_render", scale: int = 4) -> Path:
    load_env()
    settings = load_settings()
    out_dir = resolve_path(settings["paths"]["upscaled_dir"]) / batch_folder.name
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_src = batch_folder / "manifest.json"
    if manifest_src.exists():
        shutil.copy2(manifest_src, out_dir / "manifest.json")

    images: List[Path] = sorted(
        p for p in batch_folder.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )
    if not images:
        raise FileNotFoundError(f"No images found in {batch_folder}")

    if backend == "colab_manual":
        print(
            f"[upscale:colab_manual] Upload {batch_folder} to Google Drive, "
            f"run notebooks/colab_upscale.ipynb (RealESRGAN_x4plus, 4x), "
            f"and save outputs into: {out_dir}"
        )
        return out_dir

    if backend == "lan_render":
        from lan_render import RenderClient, get_pool_or_none

        pool = get_pool_or_none(mode="auto", discovery_timeout=1.5)
        if pool is None:
            raise RuntimeError(
                "No online lan-render workers found on LAN via UDP auto-discovery. "
                "Start worker on your GPU PC (start_worker.bat), or rerun with --backend colab_manual / pillow_fallback."
            )

        script_path = out_dir / "_lan_upscale_worker.py"
        script_path.write_text(LAN_WORKER_SCRIPT.strip(), encoding="utf-8")

        def _run_remote(client: RenderClient, img_path: Path) -> Path:
            dst = out_dir / img_path.with_suffix(".png").name
            elapsed = client.run_python_job(
                job_id=f"up_{img_path.stem}",
                script_path=script_path,
                args=["{in:src}", "{out}", str(scale)],
                out_path=dst,
                inputs={"src": img_path},
            )
            print(f"[upscale:lan_render] {img_path.name} -> {dst.name} ({elapsed:.1f}s)")
            return dst

        def _fallback(img_path: Path, exc: Exception) -> Path:
            dst = out_dir / img_path.with_suffix(".png").name
            print(f"[upscale:lan_render] fallback to Pillow for {img_path.name} ({exc})")
            _upscale_pillow(img_path, dst, scale)
            return dst

        try:
            pool.map_jobs(images, _run_remote, fallback_fn=_fallback)
        finally:
            script_path.unlink(missing_ok=True)

        print(f"[upscale:lan_render] Completed {len(images)} files -> {out_dir}")
        return out_dir

    if backend == "pillow_fallback":
        for idx, img in enumerate(images, 1):
            dst = out_dir / img.with_suffix(".png").name
            _upscale_pillow(img, dst, scale)
            print(f"[upscale:pillow_fallback] {idx}/{len(images)} -> {dst.name}")
        return out_dir

    raise ValueError(f"Unsupported upscale backend: {backend}")


def main() -> None:
    parser = argparse.ArgumentParser(description="4x upscale batch folder")
    parser.add_argument("--batch-dir", required=True, help="Path to data/01_raw/<batch>")
    parser.add_argument("--backend", default="lan_render", choices=["lan_render", "colab_manual", "pillow_fallback"])
    parser.add_argument("--scale", type=int, default=4)
    args = parser.parse_args()
    upscale_folder(Path(args.batch_dir), args.backend, args.scale)


if __name__ == "__main__":
    main()
