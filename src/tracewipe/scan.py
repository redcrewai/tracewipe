import argparse
import os
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from PIL import Image
from tracewipe import (clean_image, detect, documents, pipeline, svg,
                       terminal, worker)
from tracewipe.terminal import plural

GENERIC = "Unsupported file type"
NAMED_EXT = {".heic", ".heif", ".avif", ".jxl", ".psd", ".dng", ".cr2",
             ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2", ".mov", ".mp4",
             ".m4v"}
REPORT_TAGS = {"findings": "findings", "partial": "partly checked",
               "none": "nothing found", "error": "error"}
CLEAN_TAGS = {"clean": "clean", "partial": "partly checked",
              "residual": "residual data", "error": "error"}
TOTALS = {"findings": "with findings", "none": "with nothing found",
          "partial": "partly checked", "clean": "clean",
          "residual": "with residual data", "error": "failed"}


READABLE_EXT = (pipeline.SUPPORTED_EXT | pipeline.TEXT_EXT
                | {".svg", ".doc", ".xls", ".ppt", ".rtf"})
KNOWN_ERRORS = (pipeline.InputError, ValueError, OSError, SyntaxError,
                EOFError, Image.DecompressionBombError)


@dataclass
class Entry:
    path: Path
    kind: str | None = None
    reason: str = ""
    error: str = ""
    counted: bool = True
    named: bool = False
    spent: int = 0


@dataclass
class Outcome:
    status: str
    extra: str
    detail: str = ""
    found: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _files(folder: Path, recursive: bool) -> Iterator[Entry]:
    failed: list[OSError] = []
    for place, folders, names in os.walk(folder, onerror=failed.append):
        if not recursive:
            folders.clear()
        for path in (Path(place, name) for name in names):
            try:
                if path.is_file():
                    yield Entry(path)
            except OSError as e:
                yield Entry(path, error=e.strerror or str(e))
    for e in failed:
        yield Entry(Path(e.filename),
                    error=f"cannot open the folder: {e.strerror}")


def walk(path: Path, recursive: bool, skip: Path | None) -> Iterator[Entry]:
    if path.is_file():
        if skip and skip in path.resolve().parents:
            yield Entry(path, reason="inside the output folder",
                        counted=False)
            return
        yield Entry(path, named=True)
        return
    for entry in sorted(_files(path, recursive), key=lambda e: e.path):
        if not (skip and skip in entry.path.resolve().parents):
            yield entry


def classify(path: Path) -> tuple[str | None, str]:
    size = path.stat().st_size
    if size == 0:
        return None, ""
    suffix = path.suffix.lower()
    if size > pipeline.MAX_UPLOAD:
        if suffix not in READABLE_EXT:
            return None, GENERIC if suffix in NAMED_EXT else ""
        raise pipeline.InputError(
            f"File is larger than {pipeline.MAX_UPLOAD // 2**20} MB")
    data = path.read_bytes()
    try:
        kind = pipeline.detect_kind(data, path.name)
    except (pipeline.TooLargeError, pipeline.DamagedError):
        raise
    except pipeline.InputError as e:
        if str(e).startswith(GENERIC):
            return None, GENERIC if suffix in NAMED_EXT else ""
        return None, str(e)
    if kind == "text" and pipeline.safe_suffix(path.name) not in (
            pipeline.TEXT_EXT):
        return None, ""
    return kind, ""


def inspect(path: Path, kind: str,
            repo: ModuleType | None) -> tuple[list[str], list[str]]:
    data = path.read_bytes()
    if kind == "image":
        rep = detect.analyse(path, repo, None, True)
        if "error" in rep:
            raise pipeline.InputError(rep["error"])
        unchecked = detect.unchecked_layers(rep)
        found, verified = clean_image.image_findings(rep, data)
        if not verified:
            unchecked.append("File structure could not be verified")
        return found, unchecked
    if kind in ("pdf", "office", "svg"):
        if kind == "svg":
            result = svg.inspect(repo, data)
        else:
            result = (documents.inspect_pdf if kind == "pdf"
                      else documents.inspect_office)(data)
        return result.findings, result.unchecked
    text = documents.decode_text(data)[0]
    if text is None:
        return [], [documents.UNKNOWN_ENCODING]
    if len(text) > pipeline.MAX_TEXT:
        raise pipeline.InputError(
            f"Text is longer than {pipeline.MAX_TEXT:,} characters")
    cleaned, segments = documents.scan_text(text)
    return (documents.text_findings(segments),
            documents.unchecked_text(cleaned,
                                     pipeline.safe_suffix(path.name)))


def ask(process_worker: worker.Worker, action: str, path: Path,
        **details: str) -> tuple[Any, Any]:
    with tempfile.TemporaryDirectory() as temp:
        first, second = pipeline.ask(process_worker, action, Path(temp),
                                     path=str(path.resolve()), **details)
    return first, second


def explain(error: Exception) -> str:
    if isinstance(error, KNOWN_ERRORS):
        return str(error)
    return f"unexpected {type(error).__name__}: {error}"


def identify(roots: list[Path], recursive: bool, skip: Path | None,
             process_worker: worker.Worker) -> Iterator[Entry]:
    for root in roots:
        for entry in walk(root, recursive, skip):
            if entry.counted and not entry.error:
                try:
                    with process_worker.one_file():
                        entry.kind, entry.reason = ask(
                            process_worker, "classify", entry.path)
                        entry.spent = process_worker.spent
                    if entry.kind is None and entry.named:
                        entry.reason = entry.reason or (
                            GENERIC if entry.path.stat().st_size
                            else "The file is empty")
                except Exception as e:
                    entry.error = explain(e)
            yield entry


def report_one(path: Path, kind: str,
               process_worker: worker.Worker) -> Outcome:
    findings, unchecked = ask(process_worker, "inspect", path, kind=kind)
    status = ("findings" if findings else "partial" if unchecked
              else "none")
    return Outcome(status, f" ({kind})", kind, findings, unchecked)


def clean_one(path: Path, engine: pipeline.Engine, fmt: str,
              quality: int) -> Outcome:
    result = pipeline.clean_file(engine, path, path.name, fmt, quality)
    shutil.rmtree(result.download.parent.parent, ignore_errors=True)
    removed = terminal.count_lines(result.removed)
    return Outcome(result.status, f" -> {result.saved}",
                   f"{plural(removed, 'item')} removed" if removed
                   else "nothing to remove",
                   [f"still present: {a}" for a in result.after],
                   result.unchecked, result.removed, result.notes)


def handle(entry: Entry, engine: pipeline.Engine | None, fmt: str,
           quality: int, process_worker: worker.Worker) -> Outcome:
    if entry.error or entry.kind is None:
        return Outcome("error", f": {entry.error}")
    try:
        with process_worker.one_file(entry.spent):
            if engine is None:
                return report_one(entry.path, entry.kind, process_worker)
            return clean_one(entry.path, engine, fmt, quality)
    except Exception as e:
        return Outcome("error", f": {explain(e)}")


def show(entry: Entry, outcome: Outcome, tags: dict[str, str]) -> None:
    detect.emit(f"[{tags[outcome.status]}] {entry.path}{outcome.extra}")
    for line in outcome.found:
        detect.emit(f"    - {line}")
    for line in outcome.unchecked:
        detect.emit(f"    ? not checked: {line}")
    for line in outcome.notes:
        detect.emit(f"    note: {line}")
    for line in outcome.removed:
        detect.emit(f"    removed: {line}")


def row(name: str, outcome: Outcome) -> terminal.Row:
    if outcome.status == "error":
        return terminal.Row("error", name, "", [outcome.extra[2:]])
    return terminal.Row(
        outcome.status, name, outcome.detail,
        outcome.found + [f"not checked: {u}" for u in outcome.unchecked]
        + [f"note: {n}" for n in outcome.notes]
        + [f"removed: {r}" for r in outcome.removed])


def summary(verb: str, counts: Counter[str], tags: dict[str, str],
            skipped: int) -> list[str]:
    parts = [f"{counts[k]} {TOTALS[k]}" for k in tags if counts[k]]
    lines = [f"{verb} {plural(counts.total(), 'file')}"
             + (f": {', '.join(parts)}." if parts else ".")]
    if skipped:
        lines.append(f"Skipped {skipped} unsupported or empty "
                     f"{'file' if skipped == 1 else 'files'}.")
    return lines


class Run:
    def __init__(self, args: argparse.Namespace,
                 engine: pipeline.Engine | None,
                 process_worker: worker.Worker,
                 screen: terminal.Screen | None) -> None:
        self.args = args
        self.engine = engine
        self.worker = process_worker
        self.screen = screen
        self.tags = CLEAN_TAGS if engine else REPORT_TAGS
        self.counts: Counter[str] = Counter()
        self.skipped = 0
        self.passed_over = False
        self.images = False
        self.rows: list[terminal.Row] = []
        self.skipped_rows: list[terminal.Row] = []

    def name(self, path: Path) -> str:
        roots = self.args.paths
        if len(roots) == 1 and roots[0].is_dir():
            return str(path.relative_to(roots[0]))
        return str(path)

    def place(self) -> str:
        roots = self.args.paths
        if len(roots) > 1:
            return f" in {len(roots)} places"
        return f" in {roots[0]}" if roots[0].is_dir() else ""

    def skip(self, entry: Entry) -> None:
        self.skipped += entry.counted
        if not entry.reason:
            return
        self.passed_over |= entry.counted
        if self.screen is None:
            detect.emit(f"[skipped] {entry.path}: {entry.reason}")
        else:
            self.skipped_rows.append(terminal.Row(
                "skipped", self.name(entry.path), "", [entry.reason]))

    def process(self, entry: Entry) -> None:
        outcome = handle(entry, self.engine, self.args.format,
                         self.args.quality, self.worker)
        self.counts[outcome.status] += 1
        self.images |= entry.kind == "image"
        if self.screen is None:
            show(entry, outcome, self.tags)
        else:
            self.rows.append(row(self.name(entry.path), outcome))

    def files(self) -> Iterator[Entry]:
        skip = self.engine.output_dir if self.engine else None
        for entry in identify(self.args.paths, not self.args.no_recursive,
                              skip, self.worker):
            if entry.kind is None and not entry.error:
                self.skip(entry)
            else:
                yield entry

    def everything(self) -> None:
        if self.screen is None:
            for entry in self.files():
                self.process(entry)
            return
        with self.screen.busy("Looking for supported files"):
            found = list(self.files())
        amount = plural(len(found), "supported file")
        self.screen.line(f"Found {amount if found else 'no supported files'}"
                         f"{self.place()}")
        self.screen.line()
        if not found:
            return
        label = "Cleaning" if self.engine else "Scanning"
        with self.screen.progress(label, len(found)) as step:
            for entry in found:
                step(self.name(entry.path))
                self.process(entry)

    def finish(self) -> None:
        verb = "Cleaned" if self.engine else "Scanned"
        lines = summary(verb, self.counts, self.tags, self.skipped)
        if self.images and not detect.HAS_IMWATERMARK:
            lines.append(detect.NO_DECODER_NOTE)
        if self.images:
            lines.append(clean_image.LIMIT_NOTE)
        if self.screen is None:
            detect.emit("\n" + lines[0])
            for line in lines[1:]:
                detect.emit(line)
            return
        rows = self.rows + self.skipped_rows
        if rows:
            self.screen.results(rows)
            self.screen.line()
        self.screen.line(lines[0], "bold")
        if self.engine and self.counts.total() > self.counts["error"]:
            self.screen.line(f"Saved to {self.engine.output_dir}")
        for line in lines[1:]:
            self.screen.line(line, "dim")

    def code(self) -> int:
        if self.counts["error"]:
            return 2
        bad = ("findings", "residual", "partial")
        return int(self.passed_over or any(self.counts[k] for k in bad))


def options() -> argparse.Namespace:
    ap = terminal.Parser(
        prog="tracewipe-scan",
        description="Find every supported file in folders and report what "
                    "each one contains, or clean them with --clean. "
                    "Cleaning also removes author, copyright, C2PA and AI "
                    "provenance information.",
        epilog="Exit code: 0 means nothing was found, or every cleaned "
               "copy is clean and every installed check ran, 1 means "
               "something was found, remains or could not be checked, "
               "including a skipped file that is listed, 2 means an error.")
    ap.add_argument("paths", nargs="+", type=Path, metavar="PATH",
                    help="files or folders to scan")
    ap.add_argument("--no-recursive", action="store_true",
                    help="scan only the top level of each folder")
    ap.add_argument("--clean", action="store_true",
                    help="write cleaned copies to the output folder")
    ap.add_argument("-o", "--output-dir", type=Path, metavar="FOLDER",
                    help="folder for cleaned copies, with --clean "
                         "(default: output in the current folder)")
    clean_image.add_image_options(ap, "with --clean, ")
    ap.add_common()
    args = ap.parse_args()
    if not args.clean:
        if args.output_dir is not None:
            ap.error("--output-dir needs --clean")
        if args.format is not None or args.quality is not None:
            terminal.warn("--format and --quality are only used with "
                          "--clean")
    args.format = args.format or "same"
    args.quality = args.quality or clean_image.QUALITY
    return args


@terminal.interruptible
def main() -> int:
    detect.use_utf8_stdout()
    args = options()
    missing = [p for p in args.paths if not p.exists()]
    for p in missing:
        terminal.fail(f"not found: {p}")
    if missing:
        return 2
    engine = None
    if args.clean:
        engine = pipeline.load_engine(args.output_dir or Path("output"),
                                      args.repo)
        try:
            pipeline.set_output_dir(engine, str(engine.output_dir))
            for path in args.paths:
                if path.is_dir() and path.resolve().is_relative_to(
                        engine.output_dir):
                    raise pipeline.InputError(
                        f"cannot clean {path}, because files in the output "
                        f"folder {engine.output_dir} are skipped. Choose "
                        f"another output folder with -o.")
        except pipeline.InputError as e:
            pipeline.close_engine(engine)
            return terminal.fail(str(e))
        repo, info = engine.repo, engine.repo_info
    else:
        repo, info = detect.load_repo(args.repo)
    if repo is None:
        terminal.warn(info)
    process_worker = engine.worker if engine else worker.Worker(args.repo)
    screen = terminal.open_screen()
    if screen:
        screen.title("scan")
    current = Run(args, engine, process_worker, screen)
    stopped = False
    try:
        current.everything()
    except KeyboardInterrupt:
        stopped = True
    finally:
        process_worker.close()
        if engine is not None:
            pipeline.close_engine(engine)
    current.finish()
    if stopped:
        terminal.emit("stopped before every file was processed",
                      file=sys.stderr)
        return 130
    return current.code()


if __name__ == "__main__":
    sys.exit(main())
