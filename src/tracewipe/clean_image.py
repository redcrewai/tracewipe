import argparse
import io
import os
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch
import numpy as np
from PIL import Image, ImageCms, ImageOps
from tracewipe import __version__, containers, detect
from tracewipe.worker import Worker

EXT = {"png": ".png", "jpeg": ".jpg", "webp": ".webp", "gif": ".gif",
       "tiff": ".tif", "bmp": ".bmp"}
FORMATS = ("same", "png", "jpeg", "webp")
KEEP_MODES = ("RGB", "RGBA", "L", "LA", "I;16")
MAX_FRAMES = 1000
MAX_TOTAL_PIXELS = 400_000_000
NOTHING_FOUND = re.compile(r"^no |\bhas no metadata\b")
LIMIT_NOTE = ("Not checked or not removable here: invisible pixel "
              "watermarks, such as SynthID, and the perceptual hash.")
TRANSPARENT_NOTE = "cleared the colors hidden under transparent pixels"

_STRIP_LOCK = threading.Lock()


def to_srgb(im: Image.Image) -> Image.Image:
    icc = im.info.get("icc_profile")
    if not icc:
        return im
    mode = "RGBA" if im.mode in ("RGBA", "LA", "PA") else "RGB"
    try:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        dst = ImageCms.createProfile("sRGB")
        pixels = im if im.mode in ("CMYK", "LAB") else im.convert(mode)
        converted = ImageCms.profileToProfile(pixels, src, dst,
                                              outputMode=mode)
    except (OSError, ValueError, ImageCms.PyCMSError):
        return im
    return im if converted is None else converted


def with_alpha(frame: Image.Image) -> Image.Image:
    if "transparency" not in frame.info:
        return frame
    if frame.mode in ("L", "LA"):
        return frame.convert("LA")
    if frame.mode in ("RGB", "P", "PA", "RGBA"):
        return frame.convert("RGBA")
    return frame


def _fresh(frame: Image.Image) -> Image.Image:
    if frame.mode == "P":
        frame = frame.convert(
            "RGBA" if "transparency" in frame.info else "RGB")
    elif frame.mode not in KEEP_MODES:
        frame = frame.convert(
            "RGBA" if "A" in frame.getbands() else "RGB")
    return Image.frombytes(frame.mode, frame.size, frame.tobytes())


def _clear_transparent(frame: Image.Image) -> tuple[Image.Image, bool]:
    if (frame.mode not in ("RGBA", "LA")
            or frame.getchannel("A").getextrema()[0] > 0):
        return frame, False
    pixels = np.array(frame)
    transparent = pixels[..., -1] == 0
    if not pixels[transparent].any():
        return frame, False
    pixels[transparent] = 0
    return Image.frombytes(frame.mode, frame.size, pixels.tobytes()), True


def _flat(frame: Image.Image) -> Image.Image:
    if "A" not in frame.getbands():
        return frame.convert("RGB")
    white = Image.new("RGBA", frame.size, "white")
    return Image.alpha_composite(white, frame.convert("RGBA")).convert("RGB")


def check_limits(im: Image.Image, frames: int) -> None:
    pixels = im.size[0] * im.size[1]
    if pixels > detect.MAX_FRAME_PIXELS:
        raise ValueError(f"image is too large ({pixels:,} pixels per frame; "
                         f"limit {detect.MAX_FRAME_PIXELS:,})")
    if frames > MAX_FRAMES:
        raise ValueError(f"image has too many frames ({frames:,}; limit "
                         f"{MAX_FRAMES:,})")
    if pixels * frames > MAX_TOTAL_PIXELS:
        raise ValueError(f"image is too large ({pixels * frames:,} decoded "
                         f"pixels; limit {MAX_TOTAL_PIXELS:,})")


def rebuild(src: Path, dst: Path, fmt: str, quality: int) -> list[str]:
    notes: list[str] = []
    animated_out = fmt in ("gif", "webp")
    with Image.open(src,
                    formats=containers.IMAGE_FORMATS) as im:
        try:
            n = getattr(im, "n_frames", 1)
        except TypeError as e:
            raise ValueError(f"cannot decode image: {e}") from e
        keep = n if animated_out else 1
        check_limits(im, keep)
        loop = im.info.get("loop")
        first_duration = im.info.get("duration")
        frames: list[Image.Image] = []
        durations: list[int] = []
        hidden = False
        for i in range(keep):
            im.seek(i)
            f = ImageOps.exif_transpose(im.copy())
            f, cleared = _clear_transparent(_fresh(to_srgb(with_alpha(f))))
            hidden |= cleared
            frames.append(f)
            durations.append(im.info.get("duration", 100))
    if hidden:
        notes.append(TRANSPARENT_NOTE)
    if n > keep:
        notes.append(f"{fmt.upper()} output: kept frame 1 of {n}")
    if fmt == "jpeg":
        _flat(frames[0]).save(dst, "JPEG", quality=quality,
                              subsampling="4:2:0", optimize=True)
        return notes
    extra: dict[str, Any] = {"quality": quality} if fmt == "webp" else {}
    if animated_out and loop is not None:
        extra["loop"] = loop
    if animated_out and len(frames) > 1:
        if fmt == "gif" and any("A" in f.getbands() for f in frames):
            extra["disposal"] = 2
        frames[0].save(dst, fmt.upper(), save_all=True,
                       append_images=frames[1:], duration=durations,
                       **extra)
        return notes
    if fmt == "gif" and first_duration is not None:
        extra["duration"] = first_duration
    if fmt == "png":
        extra["optimize"] = True
    frames[0].save(dst, fmt.upper(), **extra)
    return notes


def output_format(src: Path, choice: str) -> str:
    with Image.open(src,
                    formats=containers.IMAGE_FORMATS) as im:
        in_fmt = (im.format or "PNG").lower()
    in_fmt = "jpeg" if in_fmt == "mpo" else in_fmt
    return in_fmt if choice == "same" else choice


def clean(src: Path, out: Path, fmt: str, quality: int,
          repo: ModuleType | None) -> list[str]:
    with tempfile.TemporaryDirectory() as td:
        rebuilt = Path(td) / ("rebuilt" + EXT[fmt])
        notes = rebuild(src, rebuilt, fmt, quality)
        out.unlink(missing_ok=True)
        if repo is not None:
            try:
                with _STRIP_LOCK, patch.object(
                        repo, "run_synthid_score", create=True,
                        return_value=None):
                    repo.clean_image(rebuilt, out, strip_all_metadata=True)
            except Exception as e:
                notes.append(f"watermarks-remover pass failed ({e}); kept "
                             f"the Pillow rebuild")
                out.unlink(missing_ok=True)
        if not out.is_file():
            shutil.copyfile(rebuilt, out)
    return notes


def container_findings(path: Path) -> list[str]:
    found = containers.residuals(path.read_bytes())
    if found is None:
        return ["output file structure could not be verified"]
    return [f"Container: {line}" for line in found]


def publish(tmp: Path, dest: Path) -> None:
    try:
        os.link(tmp, dest)
    except FileExistsError:
        raise
    except OSError:
        if os.name != "nt":
            raise
        os.rename(tmp, dest)
        return
    tmp.unlink()


def publish_unique(tmp: Path, folder: Path, stem: str, ext: str) -> Path:
    n = 0
    while True:
        tag = f"-{n}" if n else ""
        dest = folder / f"{stem}.clean{tag}{ext}"
        try:
            publish(tmp, dest)
            return dest
        except FileExistsError:
            n += 1


def summary(rep: dict[str, Any]) -> tuple[bool, list[str]]:
    lines: list[str] = []
    prov = rep.get("provenance") or {}
    if prov.get("has_c2pa"):
        lines.append("C2PA manifest")
    for f in prov.get("findings", []):
        if not NOTHING_FOUND.search(f["finding"]):
            lines.append(f"[{f['confidence']}] {f['finding']}")
    lines += rep.get("ai_hints", []) + rep.get("privacy_flags", [])
    return bool(lines), lines


def image_format(src: Path, choice: str) -> str | None:
    try:
        return output_format(src, choice)
    except Image.UnidentifiedImageError:
        return None


def clean_and_check(src: Path, out: Path, fmt: str, quality: int,
                    repo: ModuleType | None) -> dict[str, Any]:
    before = detect.analyse(src, repo, None, True)
    notes = clean(src, out, fmt, quality, repo)
    after = detect.analyse(out, repo, None, True)
    for rep in (before, after):
        if "error" in rep:
            raise ValueError(rep["error"])
    return {"notes": notes,
            "before": summary(before)[1] + [
                f"Container: {line}"
                for line in containers.residuals(src.read_bytes()) or []],
            "after": summary(after)[1] + container_findings(out),
            "unchecked": detect.unchecked_layers(after),
            "before_bytes": before["bytes"], "after_bytes": after["bytes"]}


def _print_result(src: Path, out: Path, fmt: str, notes: list[str],
                  b_lines: list[str], a_lines: list[str],
                  unchecked: list[str], before_bytes: int,
                  after_bytes: int) -> None:
    detect.emit(f"Input:  {src}  ({before_bytes:,} B)")
    detect.emit(f"Output: {out}  ({after_bytes:,} B, {fmt.upper()})")
    for n in notes:
        detect.emit(f"note: {n}")
    kept = set(a_lines)
    removed = [line for line in b_lines if line not in kept]
    detect.emit(f"\nRemoved ({len(removed)}):")
    for line in removed:
        detect.emit(f"  \u2713 {line}")
    if not b_lines:
        detect.emit("  (nothing detectable in the input)")
    detect.emit("\nStill present:")
    for line in a_lines:
        detect.emit(f"  \u2717 {line}")
    if not a_lines:
        detect.emit("  nothing detectable")
    if unchecked:
        detect.emit("\nNot checked:")
    for line in unchecked:
        detect.emit(f"  ? {line}")
    if not detect.HAS_IMWATERMARK:
        detect.emit(f"\n{detect.NO_DECODER_NOTE}")
    detect.emit(f"\n{LIMIT_NOTE}")


def main() -> int:
    detect.use_utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="tracewipe-clean",
        description="Write a cleaned copy of an image and check it.",
        epilog="Exit status: 0 means the copy is clean and every installed "
               "check ran, 1 means something remains or could not be "
               "checked, 2 means an error.")
    ap.add_argument("path", type=Path, help="image file to clean")
    ap.add_argument("-o", "--output", type=Path,
                    help="path for the cleaned copy (default: "
                         "<name>.clean.<ext> next to the input)")
    ap.add_argument("--format", default="same", choices=FORMATS,
                    help="output format (default: same as the input)")
    ap.add_argument("--quality", type=int, default=95,
                    help="JPEG and WebP quality, 1 to 100 (default: 95)")
    ap.add_argument("--repo",
                    help="use a watermarks-remover installation instead of "
                         "the bundled copy")
    ap.add_argument("--version", action="version",
                    version=f"%(prog)s {__version__}")
    args = ap.parse_args()
    if not args.path.is_file():
        detect.emit(f"not a file: {args.path}", file=sys.stderr)
        return 2
    if not 1 <= args.quality <= 100:
        detect.emit("--quality must be between 1 and 100", file=sys.stderr)
        return 2
    repo, info = detect.load_repo(args.repo)
    if repo is None:
        detect.emit(f"error: {info}", file=sys.stderr)
        return 2
    process_worker = Worker(args.repo)
    try:
        with (tempfile.TemporaryDirectory() as temp,
              process_worker.one_file()):
            return _run(args, process_worker, Path(temp))
    finally:
        process_worker.close()


def _run(args: argparse.Namespace, process_worker: Worker,
         temp: Path) -> int:
    try:
        fmt = process_worker.ask("format", temp, path=str(args.path),
                                 choice=args.format)
    except (OSError, ValueError, RuntimeError) as e:
        detect.emit(f"cannot read image {args.path}: {e}", file=sys.stderr)
        return 2
    if fmt is None:
        detect.emit(f"not a supported image: {args.path}. Use tracewipe-scan "
                    f"--clean for documents and text.", file=sys.stderr)
        return 2
    if args.output is not None:
        dest_dir = args.output.parent
        if args.output.exists() or args.output.is_symlink():
            detect.emit(f"output already exists: {args.output}; choose "
                        f"another -o", file=sys.stderr)
            return 2
    else:
        dest_dir = args.path.parent
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".tracewipe-",
                                        suffix=EXT[fmt], dir=dest_dir)
    except OSError as e:
        detect.emit(f"cannot write to {dest_dir}: {e}", file=sys.stderr)
        return 2
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        rep = process_worker.ask("image", temp, path=str(args.path),
                                 out=str(tmp), fmt=fmt, quality=args.quality)
        process_worker.close()
        if args.output is not None:
            publish(tmp, args.output)
            out = args.output
        else:
            out = publish_unique(tmp, dest_dir, args.path.stem, EXT[fmt])
    except FileExistsError:
        detect.emit(f"output already exists: {args.output}; choose another -o",
                    file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError) as e:
        detect.emit(f"cannot clean {args.path}: {e}", file=sys.stderr)
        return 2
    finally:
        process_worker.close()
        tmp.unlink(missing_ok=True)
    _print_result(args.path, out, fmt, rep["notes"], rep["before"],
                  rep["after"], rep["unchecked"], rep["before_bytes"],
                  rep["after_bytes"])
    return 1 if rep["after"] or rep["unchecked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
