import atexit
import hashlib
import importlib
import io
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, BinaryIO
from PIL import Image, ImageOps
from tracewipe import clean_image, containers, detect, documents, svg
from tracewipe.worker import Worker, WorkerError, result

MAX_UPLOAD = 100 * 1024 * 1024
MAX_STORED = 2 * 1024 ** 3
MAX_TEXT = 2_000_000
OBJECT_RE = re.compile(r"\bobject \d+")
TOO_LARGE_RE = re.compile("too large|too much memory", re.I)
PREVIEW_SIZE = 1600
RETENTION_SECONDS = 3600
WORK_PREFIX = "tracewipe-"
LOCK_NAME = ".lock"
LOCK_GRACE_SECONDS = 60
PRUNE_INTERVAL_SECONDS = 300
MAX_SEGMENTS = 5000
TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml",
            ".html", ".htm", ".log", ".srt", ".vtt", ".yaml", ".yml",
            ".ini", ".tex", ".rst"}
IMAGE_STARTS = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"II*\0", b"MM\0*")
OFFICE_EXT = set(documents.OFFICE_MAIN_TYPES.values())
SUPPORTED_EXT = documents.IMAGE_EXT | OFFICE_EXT | {".pdf"}
DAMAGED = ("The file is damaged or incomplete, or its name does not match "
           "its content")
LIMITS = {
    "image": "Invisible watermarks embedded in the pixels (SynthID, "
             "Digimarc, StegaStamp, Tree-Ring) cannot be detected or removed "
             "here. The perceptual hash stays the same by design, because "
             "it matches any close copy.",
    "pdf": "The visible content, text, fonts and attachments are not "
           "changed. Embedded images are not re-encoded; only their "
           "metadata segments are removed. Digital signatures are "
           "removed, so the copy is not signed. Paths to local files are "
           "kept and reported. Scripts, XFA forms and some custom data in "
           "nested objects are not checked.",
    "office": "The document's text, comments and tracked changes are kept, "
              "with their authors anonymized. Hidden sheets, slides and "
              "text and speaker notes are kept too, so check for them. "
              "Paragraph IDs (w14:paraId) "
              "are not changed. Sensitivity labels are kept, and digital "
              "signatures are removed. Links to local files, other "
              "workbooks and data connections are kept and reported. Unknown "
              "attributes in Excel and PowerPoint parts are not checked.",
    "svg": "The drawing, titles, descriptions and IDs are not changed, and "
           "linked files are not checked. Paths to local files, comments "
           "without AI markers and editor data, such as Inkscape settings, "
           "are kept and reported as still present. SVG images "
           "embedded in the drawing are reported as not checked.",
    "text": "Character-level cleaning cannot detect or remove statistical "
            "watermarks that are built into word choice.",
}

_LOCKS = importlib.import_module("msvcrt" if os.name == "nt" else "fcntl")


class InputError(ValueError):
    pass


class TooLargeError(InputError):
    pass


class DamagedError(InputError):
    pass


@dataclass
class Engine:
    output_dir: Path
    repo: ModuleType | None
    repo_info: str
    work_dir: Path
    lock: BinaryIO | None = None
    worker: Worker | None = None
    stop: threading.Event = field(default_factory=threading.Event)

    @property
    def uploads(self) -> Path:
        return self.work_dir / "uploads"


@dataclass
class Result:
    name: str
    kind: str
    label: str
    input_bytes: int
    output_bytes: int
    changed: bool
    saved: Path
    download: Path
    before: list[str]
    after: list[str]
    notes: list[str]
    layers: list[tuple[str, bool]]
    facts: list[tuple[str, str, str]]
    elapsed_ms: int
    removed: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    preview: tuple[Path, Path] | None = None
    segments: list[dict[str, str]] | None = None
    cleaned_text: str | None = None

    @property
    def status(self) -> str:
        if self.after:
            return "residual"
        if self.unchecked:
            return "partial"
        return "clean"

    @property
    def clean(self) -> bool:
        return self.status == "clean"

    @property
    def limits(self) -> str:
        return LIMITS[self.kind]


def removed_lines(kind: str, before: list[str],
                  after: list[str]) -> list[str]:
    def key(line: str) -> str:
        return OBJECT_RE.sub("object", line) if kind == "pdf" else line

    if kind == "image":
        return clean_image.removed_lines(before, after)
    kept = set(map(key, after))
    return [line for line in before if key(line) not in kept]


def _expired(path: Path, now: float) -> bool:
    try:
        return now - path.stat().st_mtime > RETENTION_SECONDS
    except OSError:
        return False


def try_lock(path: Path) -> BinaryIO | None:
    flags = (os.O_RDWR | os.O_CREAT | os.O_APPEND
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    handle = os.fdopen(os.open(path, flags, 0o600), "a+b")
    try:
        if os.name == "nt":
            handle.seek(0)
            _LOCKS.locking(handle.fileno(), _LOCKS.LK_NBLCK, 1)
        else:
            _LOCKS.flock(handle.fileno(), _LOCKS.LOCK_EX | _LOCKS.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _own_dir(path: Path) -> bool:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        return False
    return not hasattr(os, "getuid") or info.st_uid == os.getuid()


def remove_stale_work_dirs() -> None:
    now = time.time()
    for path in Path(tempfile.gettempdir()).glob(f"{WORK_PREFIX}*"):
        lock_file = path / LOCK_NAME
        try:
            if (not _own_dir(path) or lock_file.is_symlink()
                    or not lock_file.is_file()):
                continue
            if now - lock_file.stat().st_mtime < LOCK_GRACE_SECONDS:
                continue
            handle = try_lock(lock_file)
        except OSError:
            continue
        if handle is None:
            continue
        handle.close()
        shutil.rmtree(path, ignore_errors=True)


def stored_bytes(root: Path) -> int:
    total = 0
    for folder, _, names in os.walk(root):
        for name in names:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
    return total


def _finished_jobs(engine: Engine) -> list[Path]:
    found = []
    for download in engine.work_dir.glob("*/download"):
        try:
            if any(download.iterdir()):
                found.append((download.parent.stat().st_mtime,
                              download.parent))
        except OSError:
            continue
    return [job for _, job in sorted(found)]


def make_room(engine: Engine, needed: int) -> bool:
    excess = stored_bytes(engine.work_dir) + needed - MAX_STORED
    if excess <= 0:
        return True
    sizes = [(job, stored_bytes(job)) for job in _finished_jobs(engine)]
    if sum(size for _, size in sizes) < excess:
        return False
    for job, size in sizes:
        shutil.rmtree(job, ignore_errors=True)
        excess -= size
        if excess <= 0:
            break
    return True


def storage_full() -> str:
    return (f"Temporary storage is full (limit {MAX_STORED / 2**30:g} GB). "
            f"Add fewer files at a time, or restart TraceWipe to empty it.")


def _prune_uploads(folder: Path, now: float) -> None:
    for path in list(folder.rglob("*")):
        if path.is_file() and _expired(path, now):
            try:
                path.unlink()
            except OSError:
                continue


def prune_jobs(engine: Engine) -> None:
    now = time.time()
    if not engine.work_dir.is_dir():
        return
    for job in engine.work_dir.iterdir():
        if job == engine.uploads:
            _prune_uploads(job, now)
        elif job.is_dir() and _expired(job, now):
            shutil.rmtree(job, ignore_errors=True)


def start_pruning(engine: Engine) -> threading.Thread:
    def loop() -> None:
        while not engine.stop.wait(PRUNE_INTERVAL_SECONDS):
            prune_jobs(engine)

    thread = threading.Thread(target=loop, name="tracewipe-prune",
                              daemon=True)
    thread.start()
    return thread


def close_engine(engine: Engine) -> None:
    engine.stop.set()
    if engine.worker is not None:
        engine.worker.close()
    if engine.lock is not None:
        engine.lock.close()
        engine.lock = None
    shutil.rmtree(engine.work_dir, ignore_errors=True)


def load_engine(output_dir: Path, repo_arg: str | None,
                isolate: bool = True) -> Engine:
    remove_stale_work_dirs()
    repo, info = detect.load_repo(repo_arg)
    work_dir = Path(tempfile.mkdtemp(prefix=WORK_PREFIX))
    engine = Engine(output_dir=output_dir.resolve(), repo=repo,
                    repo_info=info, work_dir=work_dir,
                    lock=try_lock(work_dir / LOCK_NAME),
                    worker=Worker(repo_arg) if isolate else None)
    atexit.register(close_engine, engine)
    return engine


def set_output_dir(engine: Engine, value: str) -> Path:
    if not value.strip():
        raise InputError("Enter a folder path")
    path = Path(value.strip()).expanduser().resolve()
    if path.is_file():
        raise InputError(f"{path} is a file, not a folder. Enter the path "
                         f"of a folder")
    try:
        path.mkdir(parents=True, exist_ok=True)
        fd, probe = clean_image.new_file(path, "")
        os.close(fd)
        probe.unlink()
    except OSError as e:
        raise InputError(f"Cannot save to {path}: "
                         f"{e.strerror or e}") from e
    engine.output_dir = path
    return path


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_stem(name: str) -> str:
    base = re.split(r"[\\/]", name)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = re.sub(r"[^\w.-]+", "_", stem).strip("._")[:80]
    return stem or "file"


def safe_suffix(name: str) -> str:
    m = re.search(r"(\.[A-Za-z0-9]{1,8})$", name)
    return m.group(1).lower() if m else ""


def save_output(engine: Engine, stem: str, ext: str, src: Path) -> Path:
    engine.output_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = clean_image.new_file(engine.output_dir, ext)
    try:
        with os.fdopen(fd, "wb") as f, src.open("rb") as g:
            shutil.copyfileobj(g, f)
        return clean_image.publish_unique(tmp, engine.output_dir, stem, ext)
    finally:
        tmp.unlink(missing_ok=True)


def detect_kind(data: bytes, name: str) -> str:
    head = data[:8192]
    if head.startswith(b"%PDF-"):
        return "pdf"
    suffix = safe_suffix(name)
    if svg.is_svg(data) and (suffix not in TEXT_EXT - {".xml"}
                             or svg.is_valid(data)):
        return "svg"
    if head.startswith(b"{\\rtf"):
        raise InputError("RTF files are not supported, because they can hold "
                         "hidden author details. Save as .docx first.")
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        raise InputError(
            "Legacy (.doc/.xls/.ppt) or password-protected Office files are "
            "not supported. Save as .docx/.xlsx/.pptx first.")
    if head.startswith(b"PK\x03\x04"):
        try:
            documents.office_label(data)
        except ValueError as e:
            if suffix in OFFICE_EXT:
                raise DamagedError(f"{DAMAGED}: {e}") from e
            raise InputError(
                f"Only Office ZIP documents are supported: {e}") from e
        return "office"
    try:
        with Image.open(io.BytesIO(data),
                        formats=containers.IMAGE_FORMATS):
            return "image"
    except Image.DecompressionBombError as e:
        raise TooLargeError(f"Image has too many pixels: {e}") from e
    except ValueError as e:
        if head.startswith(b"\x89PNG") and TOO_LARGE_RE.search(str(e)):
            raise TooLargeError(
                "Image has compressed text or a color profile that is too "
                "large") from e
    except (OSError, SyntaxError, EOFError):
        pass
    if suffix == ".svg":
        return "svg"
    if suffix in TEXT_EXT or data.startswith(
            (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        return "text"
    if b"\x00" not in head and not head.startswith(b"%!PS"):
        try:
            data.decode("utf-8")
            return "text"
        except UnicodeDecodeError:
            pass
    if head.startswith(IMAGE_STARTS) or suffix in SUPPORTED_EXT:
        raise DamagedError(f"{DAMAGED}.")
    raise InputError(
        "Unsupported file type. Supported: images (JPEG, PNG, WebP, GIF, "
        "TIFF, BMP), PDF, Word/Excel/PowerPoint (.docx, .xlsx, .pptx) "
        "and plain-text files.")


def make_preview(src: Path, dst_stem: Path, transpose: bool) -> Path:
    with Image.open(src,
                    formats=containers.IMAGE_FORMATS) as im:
        frame = ImageOps.exif_transpose(im) if transpose else im.copy()
    frame = clean_image.to_srgb(clean_image.with_alpha(frame))
    frame = detect.eight_bit(frame)
    frame.thumbnail((PREVIEW_SIZE, PREVIEW_SIZE))
    if frame.mode in ("RGBA", "LA", "PA"):
        path = dst_stem.with_suffix(".png")
        frame.convert("RGBA").save(path, "PNG")
    else:
        path = dst_stem.with_suffix(".jpg")
        frame.convert("RGB").save(path, "JPEG", quality=90)
    return path


def image_facts(rep: dict[str, Any]) -> dict[str, str]:
    im, px = rep["image"], rep["pixels"]
    meta, st = rep["metadata"], rep["structure"]
    frames = f", {im['frames']} frames" if im["frames"] > 1 else ""
    icc = meta.get("icc_profile") or {}
    facts = {
        "Format": f"{im['format']} {im['mode']}",
        "Dimensions": f"{im['size'][0]} \u00d7 {im['size'][1]}{frames}",
        "File size": f"{rep['bytes']:,} B",
        "File SHA-256": rep["file_sha256"][:16] + "\u2026",
        "Pixel SHA-256": px["pixel_sha256"][:16] + "\u2026",
        "Perceptual hash (dHash)": px["perceptual_hash"]["dhash"],
        "EXIF tags": str(len(meta.get("exif") or {})),
        "GPS": "yes" if meta.get("gps") else "no",
        "XMP packet": "yes" if meta.get("xmp") else "no",
        "IPTC": "yes" if meta.get("iptc") else "no",
        "ICC profile": icc.get("description") or ("yes" if icc else "none"),
        "Text chunks": str(len(meta.get("text_chunks") or {})),
        "Bytes after end of image": f"{st.get('trailing_bytes', 0):,}",
    }
    q = st.get("quantization")
    if q:
        facts["JPEG encoder fingerprint"] = (
            f"{q['fingerprint']} (quality \u2248 {q['estimated_quality']})")
    return facts


def _process_image(repo: ModuleType | None, job: Path, src: Path,
                   fmt_choice: str, quality: int) -> dict[str, Any]:
    fmt = clean_image.output_format(src, fmt_choice)
    ext = clean_image.EXT[fmt]
    out = job / f"cleaned{ext}"
    notes = clean_image.clean(src, out, fmt, quality, repo)
    before = detect.analyse(src, repo, None, True)
    after = detect.analyse(out, repo, None, True)
    for rep in (before, after):
        if "error" in rep:
            raise InputError(rep["error"])
    found = clean_image.image_findings(before, src.read_bytes())[0]
    remaining, verified = clean_image.image_findings(after,
                                                     out.read_bytes())
    notes, unchecked = clean_image.split_notes(
        notes + clean_image.mark_notes(found, remaining))
    unchecked += [] if verified else [clean_image.UNVERIFIED]
    unchecked += detect.unchecked_layers(after)
    decoded = isinstance(after["pixels"].get("invisible_watermark"), dict)
    loaded = repo is not None
    stripped = loaded and not any(
        n.startswith(clean_image.STRIP_FAILED) for n in notes)
    return {
        "label": f"{before['image']['format']} image", "out": out,
        "ext": ext, "notes": notes,
        "before": found,
        "after": remaining,
        "unchecked": unchecked,
        "layers": [("Pixel rebuild (Pillow)", True),
                   ("watermarks-remover strip pass", stripped),
                   ("C2PA / AI-provenance check", loaded),
                   ("Container structure check", True),
                   ("Stable Diffusion watermark decode", decoded)],
        "facts": (image_facts(before), image_facts(after)),
        "preview": (make_preview(src, job / "preview-before", True),
                    make_preview(out, job / "preview-after", False)),
    }


def _doc_facts(data: bytes, inspection: documents.Inspection,
               label: str) -> dict[str, str]:
    return {"Type": label, "File size": f"{len(data):,} B",
            "SHA-256": sha256(data)[:16] + "\u2026",
            "Metadata items found": str(len(inspection.findings)),
            "Items not checked": str(len(inspection.unchecked))}


def _process_document(kind: str, job: Path, data: bytes,
                      name: str) -> dict[str, Any]:
    if kind == "pdf":
        label, ext = "PDF document", ".pdf"
        before = documents.inspect_pdf(data)
        cleaned, notes = documents.clean_pdf(data)
        after = documents.inspect_pdf(cleaned)
        residual = documents.pdf_value_residuals(cleaned, before.values)
        layers = [("Document info & XMP removal", True),
                  ("File ID & private app data removal", True),
                  ("Annotation author & date anonymization", True),
                  ("Unreferenced object removal", True),
                  ("Embedded JPEG metadata strip (lossless)", True),
                  ("Identity value search in output", True)]
    else:
        label = documents.office_label(data)
        ext = documents.office_extension(data, label, safe_suffix(name))
        before = documents.inspect_office(data)
        cleaned, notes = documents.clean_office(data)
        after = documents.inspect_office(cleaned)
        residual = documents.office_value_residuals(cleaned, before.values)
        layers = [("Document properties removal", True),
                  ("Author & revision-ID anonymization", True),
                  ("File path, hidden note & thumbnail removal", True),
                  ("Embedded image rebuild", True),
                  ("ZIP timestamp normalization", True),
                  ("Identity value search in output", True)]
    out = job / f"cleaned{ext}"
    out.write_bytes(cleaned)
    after.unchecked += [
        f"{n} (left as it was; not verified)" for n in notes
        if n.startswith((documents.REBUILD_FAILED, documents.PARSE_FAILED))]
    return {"label": label, "out": out, "ext": ext, "notes": notes,
            "before": before.findings, "after": after.findings + residual,
            "unchecked": after.unchecked, "layers": layers,
            "facts": (_doc_facts(data, before, label),
                      _doc_facts(cleaned, after, label))}


def _process_svg(repo: ModuleType | None, job: Path,
                 data: bytes) -> dict[str, Any]:
    before = svg.inspect(repo, data)
    cleaned, notes = svg.clean(repo, data)
    after = svg.inspect(repo, cleaned)
    out = job / "cleaned.svg"
    out.write_bytes(cleaned)
    return {"label": "SVG image", "out": out, "ext": ".svg",
            "notes": notes, "before": before.findings,
            "after": after.findings, "unchecked": after.unchecked,
            "layers": [("Metadata and XMP removal", True),
                       ("Provenance comment removal", True),
                       ("Generator attribute removal", True),
                       ("Embedded image metadata strip", True),
                       ("Comment and editor data check", True)],
            "facts": (_doc_facts(data, before, "SVG image"),
                      _doc_facts(cleaned, after, "SVG image"))}


def _text_facts(value: str, hidden: int, looks: int) -> dict[str, str]:
    return {"Characters": f"{len(value):,}",
            "Lines": f"{value.count(chr(10)) + 1:,}",
            "UTF-8 size": f"{len(value.encode('utf-8')):,} B",
            "Hidden characters": str(hidden),
            "Look-alike letters": str(looks)}


def _text_counts(segments: list[dict[str, str]]) -> tuple[int, int]:
    marks = [s for s in segments if "code" in s]
    hidden = sum(m["action"] == "removed" for m in marks)
    looks = sum(m["name"].startswith(("CYRILLIC", "GREEK")) for m in marks)
    return hidden, looks


def _copy_text(job: Path, data: bytes, ext: str) -> dict[str, Any]:
    out = job / f"cleaned{ext}"
    out.write_bytes(data)
    checked = documents.Inspection(unchecked=[documents.UNKNOWN_ENCODING])
    facts = _doc_facts(data, checked, "Text")
    return {"label": "Text", "out": out, "ext": ext, "notes": [],
            "before": [], "after": [], "unchecked": checked.unchecked,
            "layers": [("Text cleaning", False)], "facts": (facts, facts)}


def _process_text(job: Path, text: str, ext: str, bom: bytes = b"",
                  codec: str = "utf-8") -> dict[str, Any]:
    if len(text) > MAX_TEXT:
        raise InputError(f"Text is longer than {MAX_TEXT:,} characters")
    cleaned, segments = documents.scan_text(text)
    rescan = documents.scan_text(cleaned)[1]
    shown = segments[:MAX_SEGMENTS]
    if len(segments) > MAX_SEGMENTS:
        shown.append({"text": "\n(The rest of the original is not shown "
                              "here. The whole text was cleaned.)"})
    out = job / f"cleaned{ext}"
    out.write_bytes(bom + cleaned.encode(codec))
    return {
        "label": "Text", "out": out, "ext": ext, "notes": [],
        "before": documents.text_findings(segments),
        "after": documents.text_findings(rescan),
        "unchecked": documents.unchecked_text(cleaned, ext),
        "layers": [("Invisible character removal", True),
                   ("Whitespace normalization", True),
                   ("Look-alike letter repair", True)],
        "facts": (_text_facts(text, *_text_counts(segments)),
                  _text_facts(cleaned, *_text_counts(rescan))),
        "segments": shown, "cleaned_text": cleaned,
    }


def _finish(engine: Engine, job: Path, kind: str, name: str,
            in_data: bytes, r: dict[str, Any], started: float) -> Result:
    out: Path = r["out"]
    out_data = out.read_bytes()
    saved = save_output(engine, safe_stem(name), r["ext"], out)
    download = job / "download" / saved.name
    download.parent.mkdir()
    out.replace(download)
    fb, fa = r["facts"]
    return Result(
        name=name, kind=kind, label=r["label"], input_bytes=len(in_data),
        output_bytes=len(out_data), changed=in_data != out_data,
        saved=saved, download=download, before=r["before"],
        after=r["after"], notes=r["notes"], layers=r["layers"],
        facts=[(k, fb.get(k, "n/a"), fa.get(k, "n/a"))
               for k in dict.fromkeys([*fb, *fa])],
        elapsed_ms=round((time.perf_counter() - started) * 1000),
        removed=r["removed"], unchecked=r["unchecked"],
        preview=r.get("preview"),
        segments=r.get("segments"), cleaned_text=r.get("cleaned_text"))


def _new_job(engine: Engine) -> Path:
    prune_jobs(engine)
    if not make_room(engine, 1):
        raise InputError(storage_full())
    job = engine.work_dir / uuid.uuid4().hex
    job.mkdir(parents=True)
    return job


def _run(job: Path, name: str, work: Any) -> Result:
    try:
        return work()
    except InputError:
        shutil.rmtree(job, ignore_errors=True)
        raise
    except Image.DecompressionBombError as e:
        shutil.rmtree(job, ignore_errors=True)
        raise TooLargeError(f"Image has too many pixels: {e}") from e
    except (ValueError, OSError, SyntaxError, EOFError) as e:
        shutil.rmtree(job, ignore_errors=True)
        raise InputError(f"Could not process {name}: {e}") from e
    except BaseException:
        shutil.rmtree(job, ignore_errors=True)
        raise


def process(job: Path, src: Path, name: str, fmt_choice: str,
            quality: int, repo: ModuleType | None) -> dict[str, Any]:
    data = src.read_bytes()
    kind = detect_kind(data, name)
    if kind == "image":
        r = _process_image(repo, job, src, fmt_choice, quality)
    elif kind in ("pdf", "office"):
        r = _process_document(kind, job, data, name)
    elif kind == "svg":
        r = _process_svg(repo, job, data)
    else:
        text, bom, codec = documents.decode_text(data)
        suffix = safe_suffix(name)
        ext = suffix if suffix in TEXT_EXT else ".txt"
        r = (_copy_text(job, data, ext) if text is None
             else _process_text(job, text, ext, bom, codec))
    return {"kind": kind, **r,
            "removed": removed_lines(kind, r["before"], r["after"])}


def ask(process_worker: Worker, action: str, temp: Path,
        **details: Any) -> Any:
    reply = process_worker.call(action, temp, **details)
    if "refused" in reply:
        raise InputError(str(reply["refused"]))
    return result(reply)


def _inside(job: Path, value: str) -> Path:
    path = Path(value)
    if (path.is_symlink() or not path.is_file()
            or not path.resolve().is_relative_to(job.resolve())):
        raise WorkerError("the cleaning process returned a file "
                          "outside its folder")
    return path


def _process_isolated(engine: Engine, job: Path, src: Path, name: str,
                      fmt_choice: str, quality: int) -> dict[str, Any]:
    temp = job / "temp"
    temp.mkdir()
    r = ask(engine.worker, "clean", temp, job=str(job),
            path=str(src.resolve()), name=name, fmt=fmt_choice,
            quality=quality)
    try:
        if r["kind"] not in LIMITS or not safe_suffix(r["ext"]) == r["ext"]:
            raise ValueError("unknown file type")
        r["out"] = _inside(job, r["out"])
        r["layers"] = [(name, ok) for name, ok in r["layers"]]
        before, after = r["facts"]
        r["facts"] = (dict(before), dict(after))
        if r.get("preview"):
            before, after = r["preview"]
            r["preview"] = (_inside(job, before), _inside(job, after))
    except WorkerError:
        raise
    except (LookupError, TypeError, ValueError) as e:
        raise WorkerError("the cleaning process sent an invalid "
                          "reply") from e
    return r


def clean_file(engine: Engine, src: Path, name: str,
               fmt_choice: str = "same", quality: int = 95) -> Result:
    if fmt_choice not in clean_image.FORMATS:
        raise InputError("Unknown output format")
    if not 1 <= quality <= 100:
        raise InputError("Quality must be between 1 and 100")
    size = src.stat().st_size
    if size == 0:
        raise InputError("The file is empty")
    if size > MAX_UPLOAD:
        raise InputError(f"File is larger than {MAX_UPLOAD // 2**20} MB")
    started = time.perf_counter()
    data = src.read_bytes()
    job = _new_job(engine)

    def work() -> Result:
        if engine.worker is None:
            r = process(job, src, name, fmt_choice, quality, engine.repo)
        else:
            r = _process_isolated(engine, job, src, name, fmt_choice,
                                  quality)
        return _finish(engine, job, r["kind"], name, data, r, started)

    return _run(job, name, work)


def clean_text(engine: Engine, text: str) -> Result:
    if not text.strip():
        raise InputError("Paste or type some text first")
    started = time.perf_counter()
    job = _new_job(engine)
    name = f"pasted-text-{time.strftime('%Y%m%d-%H%M%S')}.txt"

    def work() -> Result:
        r = _process_text(job, text, ".txt")
        r["removed"] = removed_lines("text", r["before"], r["after"])
        return _finish(engine, job, "text", name, text.encode("utf-8"), r,
                       started)

    return _run(job, name, work)
