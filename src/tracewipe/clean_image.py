import argparse
import io
import os
import re
import secrets
import shutil
import tempfile
import threading
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch
import numpy as np
from PIL import Image, ImageCms, ImageOps
from tracewipe import containers, detect, terminal
from tracewipe.worker import Worker

EXT = {"png": ".png", "jpeg": ".jpg", "webp": ".webp", "gif": ".gif",
       "tiff": ".tif", "bmp": ".bmp"}
FORMATS = ("same", "png", "jpeg", "webp")
QUALITY = 95
KEEP_MODES = ("RGB", "RGBA", "L", "LA", "I;16")
MAX_FRAMES = 1000
MAX_TOTAL_PIXELS = 400_000_000
LIMIT_NOTE = ("Not checked or not removable here: invisible pixel "
              "watermarks, such as SynthID, and the perceptual hash.")
EXISTS = "output already exists: {}. Choose another path with -o."
UNVERIFIED = "Output file structure could not be verified"
STRIP_FAILED = "watermarks-remover pass failed"
TRANSPARENT_NOTE = "cleared the colors hidden under transparent pixels"
DEPTH_NOTE = "reduced 16-bit values to 8 bits"
COLORS_NOTE = "reduced the colors, because GIF allows 256 per frame"
STEALTH_NOTE = "cleared a prompt hidden in the lowest bits of the pixels"
MARK_UNREADABLE = ("The invisible watermark can no longer be read in the "
                   "copy. This does not show that it is gone")
FIRST_ONLY = "Only the first of"
LISTED_TWICE_RE = re.compile(
    r"JPEG APP\d+ segment '|non-standard PNG chunk '"
    r"|\d+ bytes appended after end-of-image ")

_STRIP_LOCK = threading.Lock()


def to_srgb(im: Image.Image) -> Image.Image:
    icc = im.info.get("icc_profile")
    if not icc:
        return im
    mode = "RGBA" if im.mode in ("RGBA", "LA", "PA") else "RGB"
    try:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        dst = ImageCms.createProfile("sRGB")
        if (im.mode in ("L", "LA", "I;16", "I;16B")
                and src.profile.xcolor_space.strip() == "GRAY"):
            gray = ImageCms.profileToProfile(
                detect.eight_bit(im).convert("L"), src, dst,
                outputMode="RGB").convert("L")
            if im.mode == "LA":
                gray.putalpha(im.getchannel("A"))
            return gray
        pixels = (im if im.mode in ("CMYK", "LAB")
                  else detect.eight_bit(im).convert(mode))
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


def _native_depth(frame: Image.Image, fmt: str) -> Image.Image:
    if frame.mode in ("I", "F"):
        raise ValueError("32-bit grayscale images are not supported, because "
                         "their values cannot be kept. Convert the image to "
                         "8 or 16 bits first.")
    if not frame.mode.startswith("I;16"):
        return frame
    if fmt not in ("png", "tiff"):
        return detect.eight_bit(frame)
    return Image.fromarray(np.asarray(frame).astype("<u2"))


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


def without_stealth(frame: Image.Image) -> tuple[Image.Image, bool]:
    if not (mark := detect.stealth_mark(frame)):
        return frame, False
    pixels = np.array(frame)
    if mark in detect.STEALTH_ALPHA:
        alpha = pixels[..., 3]
        pixels[..., 3] = np.where(alpha > 1, alpha | 1, 0)
    else:
        pixels[..., :3] &= 0xFE
    cleaned = frame.copy()
    cleaned.paste(Image.fromarray(pixels))
    return cleaned, True


def _indexed(frame: Image.Image) -> tuple[Image.Image, bool]:
    rgba = frame.convert("RGBA")
    found = rgba.getcolors(256)
    if found is None or "A" not in frame.getbands():
        return frame, found is None
    pixels = np.frombuffer(rgba.tobytes(), ">u4")
    colors = np.sort(np.frombuffer(
        b"".join(bytes(color) for _, color in found), ">u4"))
    index = np.searchsorted(colors, pixels).astype(np.uint8)
    out = Image.frombytes("P", frame.size, index.tobytes())
    out.putpalette(np.frombuffer(colors.tobytes(), np.uint8)
                   .reshape(-1, 4)[:, :3].tobytes())
    if colors[0] == 0:
        out.info["transparency"] = 0
    return out, False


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
    marked = False
    containers.check_pages(src.read_bytes())
    with Image.open(src,
                    formats=containers.IMAGE_FORMATS) as im:
        try:
            n = getattr(im, "n_frames", 1)
        except (TypeError, IndexError) as e:
            raise ValueError(f"the image is damaged: {e}") from e
        keep = n if animated_out else 1
        check_limits(im, keep)
        loop = im.info.get("loop")
        first_duration = im.info.get("duration")
        frames: list[Image.Image] = []
        durations: list[int] = []
        hidden = reduced = fewer = False
        for i in range(keep):
            im.seek(i)
            deep = ";16" in str(im.tile) or im.mode.startswith("I;16")
            f, stealth = without_stealth(im.copy())
            marked |= stealth
            f = ImageOps.exif_transpose(f)
            f = _native_depth(to_srgb(with_alpha(f)), fmt)
            reduced |= deep and f.mode != "I;16"
            f, cleared = _clear_transparent(_fresh(f))
            hidden |= cleared
            if fmt == "gif":
                f, lossy = _indexed(f)
                fewer |= lossy
            frames.append(f)
            durations.append(im.info.get("duration", 100))
    if marked:
        notes.append(STEALTH_NOTE)
    if hidden:
        notes.append(TRANSPARENT_NOTE)
    if reduced:
        notes.append(DEPTH_NOTE)
    if fewer:
        notes.append(COLORS_NOTE)
    if n > keep and im.format == "MPO":
        notes.append(f"{fmt.upper()} output: kept frame 1 of {n}")
    elif n > keep:
        notes.append(f"{FIRST_ONLY} {n} pages or frames is in the copy. Keep "
                     f"the original")
    if fmt == "jpeg":
        _flat(frames[0]).save(dst, "JPEG", quality=quality,
                              subsampling="4:2:0", optimize=True)
        return notes
    extra: dict[str, Any] = {"quality": quality} if fmt == "webp" else {}
    if animated_out and loop is not None:
        extra["loop"] = loop
    if animated_out and len(frames) > 1:
        if fmt == "gif" and any(f.mode == "P" or "A" in f.getbands()
                                for f in frames):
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
        cleaned = Path(td) / ("cleaned" + EXT[fmt])
        if repo is not None:
            try:
                with _STRIP_LOCK, patch.object(
                        repo, "run_synthid_score", create=True,
                        return_value=None):
                    repo.clean_image(rebuilt, cleaned,
                                     strip_all_metadata=True)
            except Exception as e:
                notes.append(f"{STRIP_FAILED} ({e}); kept the Pillow rebuild")
                cleaned.unlink(missing_ok=True)
        shutil.copyfile(cleaned if cleaned.is_file() else rebuilt, out)
    return notes


def split_notes(notes: list[str]) -> tuple[list[str], list[str]]:
    lost = [n for n in notes if n.startswith(FIRST_ONLY)]
    return [n for n in notes if n not in lost], lost


def image_findings(rep: dict[str, Any],
                   data: bytes) -> tuple[list[str], bool]:
    lines = summary(rep)[1]
    found = containers.residuals(data)
    if found is None:
        return lines, False
    return ([line for line in lines if not LISTED_TWICE_RE.match(line)]
            + [f"Container: {line}" for line in found]), True


def publish(tmp: Path, dest: Path) -> None:
    try:
        os.link(tmp, dest)
    except FileExistsError:
        raise
    except OSError:
        if os.name == "nt":
            os.rename(tmp, dest)
            return
        os.close(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        try:
            os.replace(tmp, dest)
        except OSError:
            dest.unlink()
            raise
        return
    tmp.unlink()


def new_file(folder: Path, ext: str) -> tuple[int, Path]:
    path = folder.absolute() / f".tracewipe-{secrets.token_hex(8)}{ext}"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.open(path, flags, 0o600), path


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
        if not detect.NOTHING_FOUND.search(f["finding"]):
            lines.append(f"[{f['confidence']}] {f['finding']}")
    lines += rep.get("ai_hints", []) + rep.get("privacy_flags", [])
    return bool(lines), lines


def removed_lines(before: list[str], after: list[str]) -> list[str]:
    kept = set(after)
    return [line for line in before
            if line not in kept and not detect.is_pixel_mark(line)]


def mark_notes(before: list[str], after: list[str]) -> list[str]:
    lost = (any(map(detect.is_pixel_mark, before))
            and not any(map(detect.is_pixel_mark, after)))
    return [MARK_UNREADABLE] if lost else []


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
    found = image_findings(before, src.read_bytes())[0]
    remaining, verified = image_findings(after, out.read_bytes())
    notes, unchecked = split_notes(notes + mark_notes(found, remaining))
    unchecked += [] if verified else [UNVERIFIED]
    return {"notes": notes,
            "before": found,
            "after": remaining,
            "unchecked": unchecked + detect.unchecked_layers(after),
            "before_bytes": before["bytes"], "after_bytes": after["bytes"]}


def _print_result(src: Path, out: Path, fmt: str, notes: list[str],
                  b_lines: list[str], a_lines: list[str],
                  unchecked: list[str], before_bytes: int,
                  after_bytes: int) -> None:
    detect.emit(f"Input:  {src}  ({before_bytes:,} B)")
    detect.emit(f"Output: {out}  ({after_bytes:,} B, {fmt.upper()})")
    for n in notes:
        detect.emit(f"note: {n}")
    removed = removed_lines(b_lines, a_lines)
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


def _show_result(screen: terminal.Screen, src: Path, out: Path,
                 rep: dict[str, Any]) -> None:
    removed = removed_lines(rep["before"], rep["after"])
    state = ("residual" if rep["after"] else "partial" if rep["unchecked"]
             else "clean")
    screen.results([terminal.Row(
        state, str(src),
        f"{rep['before_bytes']:,} B to {rep['after_bytes']:,} B")])
    screen.line(f"Saved to {out}")
    screen.line()
    screen.facts([("Removed", removed or ["nothing to remove"]),
                  ("Still present", rep["after"] or ["nothing detectable"]),
                  ("Not checked", rep["unchecked"]),
                  ("Notes", rep["notes"])])
    screen.line()
    if not detect.HAS_IMWATERMARK:
        screen.line(detect.NO_DECODER_NOTE, "dim")
    screen.line(LIMIT_NOTE, "dim")


def add_image_options(ap: argparse.ArgumentParser, when: str = "") -> None:
    ap.add_argument("--format", choices=FORMATS,
                    help=f"{when}image output format (default: same as the "
                         f"input)")
    ap.add_argument("--quality", metavar="N",
                    type=terminal.whole_number(1, 100),
                    help=f"{when}JPEG and WebP quality, 1 to 100 (default: "
                         f"{QUALITY})")


@terminal.interruptible
def main() -> int:
    detect.use_utf8_stdout()
    ap = terminal.Parser(
        prog="tracewipe-clean",
        description="Write a cleaned copy of an image and check it. "
                    "Cleaning also removes author, copyright, C2PA and AI "
                    "provenance information.",
        epilog="Exit code: 0 means the copy is clean and every installed "
               "check ran, 1 means something remains or could not be "
               "checked, 2 means an error.")
    ap.add_argument("path", type=Path, metavar="IMAGE",
                    help="image file to clean")
    ap.add_argument("-o", "--output", type=Path, metavar="FILE",
                    help="path for the cleaned copy (default: "
                         "<name>.clean.<ext> next to the input)")
    add_image_options(ap)
    ap.add_common()
    args = ap.parse_args()
    args.format = args.format or "same"
    args.quality = args.quality or QUALITY
    if not args.path.is_file():
        return terminal.fail(f"not a file: {args.path}")
    repo, info = detect.load_repo(args.repo)
    if repo is None:
        return terminal.fail(info)
    process_worker = Worker(args.repo)
    try:
        with (tempfile.TemporaryDirectory() as temp,
              process_worker.one_file()):
            screen = terminal.open_screen()
            if screen:
                screen.title("clean")
            return _run(args, process_worker, Path(temp), screen)
    finally:
        process_worker.close()


def _run(args: argparse.Namespace, process_worker: Worker, temp: Path,
         screen: terminal.Screen | None) -> int:
    try:
        fmt = process_worker.ask("format", temp, path=str(args.path),
                                 choice=args.format)
    except (OSError, ValueError, RuntimeError) as e:
        return terminal.fail(f"cannot read image {args.path}: {e}")
    if fmt is None:
        return terminal.fail(f"not a supported image: {args.path}. Use "
                             f"tracewipe-scan --clean for documents and "
                             f"text.")
    if args.output is not None:
        dest_dir = args.output.parent
        if args.output.exists() or args.output.is_symlink():
            return terminal.fail(EXISTS.format(args.output))
    else:
        dest_dir = args.path.parent
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = new_file(dest_dir, EXT[fmt])
    except OSError as e:
        return terminal.fail(f"cannot write to {dest_dir}: "
                             f"{e.strerror or e}")
    os.close(fd)
    try:
        with (screen.busy(f"Cleaning {args.path.name}") if screen
              else nullcontext()):
            rep = process_worker.ask(
                "image", temp, path=str(args.path), out=str(tmp), fmt=fmt,
                quality=args.quality)
        process_worker.close()
        if args.output is not None:
            publish(tmp, args.output)
            out = args.output
        else:
            out = publish_unique(tmp, dest_dir, args.path.stem, EXT[fmt])
    except FileExistsError:
        return terminal.fail(EXISTS.format(args.output))
    except (OSError, ValueError, RuntimeError) as e:
        return terminal.fail(f"cannot clean {args.path}: {e}")
    finally:
        process_worker.close()
        tmp.unlink(missing_ok=True)
    if screen:
        _show_result(screen, args.path, out, rep)
    else:
        _print_result(args.path, out, fmt, rep["notes"], rep["before"],
                      rep["after"], rep["unchecked"], rep["before_bytes"],
                      rep["after_bytes"])
    return 1 if rep["after"] or rep["unchecked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
