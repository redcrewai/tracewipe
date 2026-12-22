import argparse
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from PIL import Image
from tracewipe import (__version__, clean_image, containers, detect,
                       documents, pipeline, svg, worker)

GENERIC = "Unsupported file type"
REPORT_TAGS = {"findings": "findings", "partial": "partly checked",
               "none": "nothing found", "error": "error"}
CLEAN_TAGS = {"clean": "clean", "partial": "partly checked",
              "residual": "residual data", "error": "error"}
TOTALS = {"findings": "with findings", "none": "with nothing found",
          "partial": "partly checked", "clean": "clean",
          "residual": "with residual data", "error": "failed"}


def walk(path: Path, recursive: bool, skip: Path | None) -> Iterator[Path]:
    if path.is_file():
        if skip and skip in path.resolve().parents:
            detect.emit(f"[skipped] {path}: inside the output folder")
            return
        yield path
        return
    found = path.rglob("*") if recursive else path.iterdir()
    for p in sorted(found):
        if p.is_file() and not (skip and skip in p.resolve().parents):
            yield p


def classify(path: Path) -> tuple[str | None, str]:
    size = path.stat().st_size
    if size == 0:
        return None, ""
    if size > pipeline.MAX_UPLOAD:
        raise pipeline.InputError(
            f"File is larger than {pipeline.MAX_UPLOAD // 2**20} MB")
    data = path.read_bytes()
    try:
        kind = pipeline.detect_kind(data, path.name)
    except pipeline.InputError as e:
        return None, "" if str(e).startswith(GENERIC) else str(e)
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
        found = containers.residuals(data)
        if found is None:
            unchecked.append("File structure could not be verified")
        return clean_image.summary(rep)[1] + [
            f"Container: {line}" for line in found or []], unchecked
    if kind in ("pdf", "office", "svg"):
        if kind == "svg":
            result = svg.inspect(repo, data)
        else:
            result = (documents.inspect_pdf if kind == "pdf"
                      else documents.inspect_office)(data)
        return result.findings, result.unchecked
    text = documents.decode_text(data)[0]
    if len(text) > pipeline.MAX_TEXT:
        raise pipeline.InputError(
            f"Text is longer than {pipeline.MAX_TEXT:,} characters")
    return documents.text_findings(documents.scan_text(text)[1]), []


def show(tag: str, path: Path, extra: str,
         items: list[tuple[str, str]]) -> None:
    detect.emit(f"[{tag}] {path}{extra}")
    for mark, line in items:
        detect.emit(f"    {mark} {line}")


def ask(process_worker: worker.Worker, action: str, path: Path,
        **details: str) -> tuple[Any, Any]:
    with tempfile.TemporaryDirectory() as temp:
        first, second = pipeline.ask(process_worker, action, Path(temp),
                                     path=str(path.resolve()), **details)
    return first, second


def report_one(path: Path, kind: str, process_worker: worker.Worker) -> str:
    findings, unchecked = ask(process_worker, "inspect", path, kind=kind)
    status = ("findings" if findings else "partial" if unchecked
              else "none")
    show(REPORT_TAGS[status], path, f" ({kind})",
         [("-", f) for f in findings]
         + [("?", f"not checked: {u}") for u in unchecked])
    return status


def clean_one(path: Path, engine: pipeline.Engine, fmt: str,
              quality: int) -> str:
    result = pipeline.clean_file(engine, path, path.name, fmt, quality)
    shutil.rmtree(result.download.parent.parent, ignore_errors=True)
    show(CLEAN_TAGS[result.status], path, f" -> {result.saved}",
         [("-", f"still present: {a}") for a in result.after]
         + [("?", f"not checked: {u}") for u in result.unchecked])
    return result.status


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def summarise(verb: str, counts: Counter[str], tags: dict[str, str],
              skipped: int) -> None:
    done = sum(counts.values())
    parts = [f"{counts[k]} {TOTALS[k]}" for k in tags if counts[k]]
    print(f"\n{verb} {plural(done, 'file')}"
          + (f": {', '.join(parts)}." if parts else "."))
    if skipped:
        print(f"Skipped {skipped} unsupported or empty "
              f"{'file' if skipped == 1 else 'files'}.")


def main() -> int:
    detect.use_utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="tracewipe-scan",
        description="Find every supported file in folders and report what "
                    "each one contains, or clean them with --clean.",
        epilog="Exit status: 0 means nothing was found, or every cleaned "
               "copy is clean and every installed check ran, 1 means "
               "something was found, remains or could not be checked, 2 "
               "means an error.")
    ap.add_argument("paths", nargs="+", type=Path,
                    help="files or folders to scan")
    ap.add_argument("--no-recursive", action="store_true",
                    help="scan only the top level of each folder")
    ap.add_argument("--clean", action="store_true",
                    help="write cleaned copies to the output folder")
    ap.add_argument("-o", "--output-dir", type=Path,
                    help="folder for cleaned copies, with --clean "
                         "(default: output in the current folder)")
    ap.add_argument("--format", default="same",
                    choices=clean_image.FORMATS,
                    help="image output format, with --clean (default: "
                         "same as the input)")
    ap.add_argument("--quality", type=int, default=95,
                    help="JPEG and WebP quality, 1 to 100 (default: 95)")
    ap.add_argument("--repo",
                    help="use a watermarks-remover installation instead of "
                         "the bundled copy")
    ap.add_argument("--version", action="version",
                    version=f"%(prog)s {__version__}")
    args = ap.parse_args()
    if not args.clean and args.output_dir is not None:
        ap.error("--output-dir needs --clean")
    if not 1 <= args.quality <= 100:
        ap.error("--quality must be between 1 and 100")
    missing = [p for p in args.paths if not p.exists()]
    for p in missing:
        detect.emit(f"not found: {p}", file=sys.stderr)
    if missing:
        return 2
    engine = None
    if args.clean:
        engine = pipeline.load_engine(args.output_dir or Path("output"),
                                      args.repo)
        try:
            pipeline.set_output_dir(engine, str(engine.output_dir))
        except pipeline.InputError as e:
            pipeline.close_engine(engine)
            detect.emit(f"error: {e}", file=sys.stderr)
            return 2
        repo, info = engine.repo, engine.repo_info
    else:
        repo, info = detect.load_repo(args.repo)
    if repo is None:
        print(f"warning: {info}", file=sys.stderr)
    process_worker = engine.worker if engine else worker.Worker(args.repo)
    counts: Counter[str] = Counter()
    kinds: set[str] = set()
    skipped = 0

    def handle(path: Path) -> str | None:
        kind, reason = ask(process_worker, "classify", path)
        if kind is None:
            if reason:
                detect.emit(f"[skipped] {path}: {reason}")
            return None
        kinds.add(kind)
        if engine is None:
            return report_one(path, kind, process_worker)
        return clean_one(path, engine, args.format, args.quality)

    skip = engine.output_dir if engine else None
    try:
        for root in args.paths:
            for path in walk(root, not args.no_recursive, skip):
                try:
                    with process_worker.one_file():
                        status = handle(path)
                    if status is None:
                        skipped += 1
                        continue
                except (pipeline.InputError, ValueError, OSError,
                        SyntaxError, EOFError,
                        Image.DecompressionBombError) as e:
                    status = "error"
                    show("error", path, f": {e}", [])
                except Exception as e:
                    status = "error"
                    show("error", path, f": unexpected "
                                        f"{type(e).__name__}: {e}", [])
                counts[status] += 1
    finally:
        process_worker.close()
        if engine is not None:
            pipeline.close_engine(engine)
    if engine is None:
        summarise("Scanned", counts, REPORT_TAGS, skipped)
        bad = counts["findings"] + counts["partial"]
    else:
        summarise("Cleaned", counts, CLEAN_TAGS, skipped)
        bad = counts["residual"] + counts["partial"]
    if "image" in kinds and not detect.HAS_IMWATERMARK:
        print(detect.NO_DECODER_NOTE)
    if counts["error"]:
        return 2
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
