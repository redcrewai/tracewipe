import ctypes
import faulthandler
import importlib
import json
import os
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, BinaryIO
from PIL import Image
from tracewipe import clean_image, detect, pipeline, scan
from tracewipe.terminal import shortened

JOB_EXTENDED_LIMITS = 9
JOB_FLAGS = 0x200 | 0x400 | 0x2000
RESOURCE = (None if os.name == "nt"
            else importlib.import_module("resource"))
REPORT_LISTS = ("before", "after", "notes", "unchecked", "removed")


class _BasicLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64),
                ("job_time", ctypes.c_int64),
                ("flags", ctypes.c_uint32),
                ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t),
                ("active_processes", ctypes.c_uint32),
                ("affinity", ctypes.c_size_t),
                ("priority", ctypes.c_uint32),
                ("scheduling", ctypes.c_uint32)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicLimits),
                ("io_counters", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t),
                ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t),
                ("peak_job_memory", ctypes.c_size_t)]


def _limit_windows(memory: int) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetInformationJobObject.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p,
                                                ctypes.c_void_p]
    limits = _ExtendedLimits(job_memory=memory)
    limits.basic.flags = JOB_FLAGS
    job = kernel.CreateJobObjectW(None, None)
    if (not job or not kernel.SetInformationJobObject(
            job, JOB_EXTENDED_LIMITS, ctypes.byref(limits),
            ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(
                job, kernel.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())


def _limit_posix(memory: int) -> None:
    for kind, limit in ((RESOURCE.RLIMIT_AS, memory),
                        (RESOURCE.RLIMIT_CORE, 0)):
        try:
            RESOURCE.setrlimit(kind, (limit, RESOURCE.getrlimit(kind)[1]))
        except (OSError, ValueError):
            continue


def _short_report(report: dict[str, Any]) -> dict[str, Any]:
    return report | {key: shortened(report[key]) for key in REPORT_LISTS}


def _clean(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    return _short_report(pipeline.process(
        Path(request["job"]), Path(request["path"]), request["name"],
        request["fmt"], request["quality"], repo))


def _classify(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    return scan.classify(Path(request["path"]))


def _inspect(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    return [shortened(lines) for lines in scan.inspect(
        Path(request["path"]), request["kind"], repo)]


def _detect(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    return detect.analyse(Path(request["path"]), repo,
                          request["synthid_dir"], request["tools"])


def _format(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    return clean_image.image_format(Path(request["path"]), request["choice"])


def _image(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    return _short_report(clean_image.clean_and_check(
        Path(request["path"]), Path(request["out"]), request["fmt"],
        request["quality"], repo))


ACTIONS: dict[str, Callable[[ModuleType | None, dict[str, Any]], Any]] = {
    "clean": _clean, "classify": _classify, "inspect": _inspect,
    "detect": _detect, "format": _format, "image": _image}


def answer(repo: ModuleType | None, request: dict[str, Any]
           ) -> dict[str, Any]:
    tempfile.tempdir = request["temp"]
    try:
        return {"result": ACTIONS[request["action"]](repo, request)}
    except pipeline.InputError as e:
        return {"refused": str(e)}
    except (ValueError, OSError, SyntaxError, EOFError,
            Image.DecompressionBombError) as e:
        return {"error": str(e)}
    except Exception as e:
        return {"failed": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc()}


def private_streams() -> tuple[BinaryIO, BinaryIO]:
    requests = os.fdopen(os.dup(0), "rb")
    replies = os.fdopen(os.dup(1), "wb")
    empty = os.open(os.devnull, os.O_RDWR)
    os.dup2(empty, 0)
    os.dup2(empty, 1)
    os.close(empty)
    return requests, replies


def main() -> None:
    requests, replies = private_streams()
    limit = _limit_windows if os.name == "nt" else _limit_posix
    limit(int(sys.argv[1]))
    seconds = int(sys.argv[2])
    repo = detect.load_repo(sys.argv[3] or None)[0]
    with open(os.devnull, "w") as ignored:
        for line in requests:
            faulthandler.dump_traceback_later(seconds, exit=True,
                                              file=ignored)
            reply = answer(repo, json.loads(line))
            replies.write(json.dumps(reply, default=str).encode() + b"\n")
            replies.flush()
            faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    main()
