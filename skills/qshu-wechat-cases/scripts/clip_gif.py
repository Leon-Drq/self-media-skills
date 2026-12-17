"""Cut a local video into a size-limited GIF without shortening the requested action."""
import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageChops, ImageSequence


def inspect_gif(path, seconds, fps):
    elapsed = frames = 0
    first = None
    changed = False
    with Image.open(path) as animation:
        if animation.format != "GIF":
            raise ValueError("FFmpeg did not produce a GIF.")
        width, height = animation.size
        for frame in ImageSequence.Iterator(animation):
            frames += 1
            elapsed += frame.info.get("duration", 0)
            if first is None:
                first = frame.convert("RGB")
            elif not changed:
                delta = ImageChops.difference(first, frame.convert("RGB"))
                changed = delta.getbbox() is not None
    if frames < 2 or not changed:
        raise ValueError("No visual change in the GIF. Choose a longer or moving segment.")
    if abs(elapsed / 1000 - seconds) > 1 / fps + 0.02:
        raise ValueError(f"Expected {seconds:g}s, got {elapsed / 1000:g}s. Check the end time.")
    return dict(width=width, height=height, frames=frames, seconds=elapsed / 1000,
                bytes=path.stat().st_size, fps=fps)


def render(args, target, width, fps, colors):
    # Derive square-pixel height from display aspect ratio, including anamorphic input.
    graph = (
        f"[0:v:0]fps={fps},scale=w='min(iw,{width})':h='max(1,round(ow/dar))'"
        ":flags=lanczos,setsar=1,split[v][p];"
        f"[p]palettegen=max_colors={colors}[pal];"
        "[v][pal]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle[out]"
    )
    cmd = [args.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", str(args.start), "-t", str(args.end - args.start),
           "-i", str(args.input.resolve()), "-filter_complex", graph,
           "-map", "[out]", "-an", "-loop", "0", str(target)]
    result = subprocess.run(cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
    if target.is_file() and not target.stat().st_size:
        raise ValueError("No video frames found. Check the selected time range.")
    if result.returncode:
        raise ValueError("FFmpeg failed: " + result.stderr.decode(errors="replace").strip()[-800:])


def export(args):
    if not args.input.is_file():
        raise ValueError(f"Input video not found: {args.input}")
    if args.output.suffix.lower() != ".gif":
        raise ValueError("Output filename must end in .gif.")
    if args.output.exists() or args.output.is_symlink():
        raise ValueError(f"Output already exists: {args.output}")
    if not shutil.which(args.ffmpeg):
        raise ValueError("FFmpeg not found. Supply --ffmpeg with the executable path.")
    if not (0 <= args.start < args.end < math.inf and 0 < args.max_mb < math.inf
            and args.width >= 1 and 1 <= args.fps <= 50):
        raise ValueError("Require 0 <= start < end, positive width and max-mb, and fps 1-50.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    smallest = math.inf
    with tempfile.TemporaryDirectory() as work:
        # Preserve the time range. Reduce palette and resolution before frame rate.
        for step, (scale, rate, colors) in enumerate([
            (1, 1, 256), (1, 1, 160), (.85, 1, 128), (.75, .85, 128),
            (.65, .75, 96), (.5, .65, 80), (.38, .5, 64)
        ]):
            path = Path(work) / f"{step}.gif"
            fps = max(1, round(args.fps * rate))
            render(args, path, max(1, round(args.width * scale)), fps, colors)
            size = path.stat().st_size
            smallest = min(smallest, size)
            if size <= args.max_mb * 1_000_000:
                info = inspect_gif(path, args.end - args.start, fps)
                with path.open("rb") as source, args.output.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
                return dict(output=str(args.output), start=args.start, end=args.end, **info)
            path.unlink()
    raise ValueError(f"Smallest GIF was {smallest} bytes. Raise --max-mb or choose a shorter clip.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--start", type=float, required=True, help="Start in seconds")
    parser.add_argument("--end", type=float, required=True, help="End in seconds")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--max-mb", type=float, default=3, help="Decimal MB (default 3)")
    parser.add_argument("--width", type=int, default=600)
    parser.add_argument("--fps", type=int, default=12)
    args = parser.parse_args()
    try:
        print(json.dumps(export(args)))
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        print(f"clip_gif: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
