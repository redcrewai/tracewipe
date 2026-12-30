import json
import os
import queue
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

TIME_LIMIT = 300
MEMORY_LIMIT = 6 * 1024 ** 3
MAX_REPLY = 512 * 1024 ** 2
POLL_SECONDS = 0.5
EXIT_SECONDS = 10
COMMAND = [sys.executable, "-P", "-X", "utf8", "-m",
           "tracewipe.worker_main"]


class WorkerError(ValueError):
    pass


def result(reply: dict[str, Any]) -> Any:
    if "error" in reply:
        raise ValueError(str(reply["error"]))
    if "failed" in reply:
        problem = RuntimeError(str(reply["failed"]))
        problem.add_note(str(reply.get("trace", "")))
        raise problem
    return reply.get("result")


class Worker:
    def __init__(self, repo_arg: str | None) -> None:
        self.repo_arg = repo_arg
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._lines: queue.SimpleQueue[bytes] = queue.SimpleQueue()
        self._reader: threading.Thread | None = None
        self._ticks = 0
        self._sharing = False

    def _start(self) -> subprocess.Popen[bytes]:
        windows = os.name == "nt"
        self._process = subprocess.Popen(
            [*COMMAND, str(MEMORY_LIMIT), str(TIME_LIMIT + EXIT_SECONDS),
             self.repo_arg or ""],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
            start_new_session=not windows)
        self._lines = queue.SimpleQueue()
        self._reader = threading.Thread(
            target=self._read, args=(self._process, self._lines), daemon=True)
        self._reader.start()
        return self._process

    @staticmethod
    def _read(process: subprocess.Popen[bytes],
              lines: queue.SimpleQueue[bytes]) -> None:
        with process.stdout:
            while line := process.stdout.readline(MAX_REPLY):
                lines.put(line)
        lines.put(b"")

    def _stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if os.name != "nt" and process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.kill()
        process.wait()
        self._reader.join(EXIT_SECONDS)
        try:
            process.stdin.close()
        except OSError:
            return

    @property
    def spent(self) -> int:
        return round(TIME_LIMIT / POLL_SECONDS) - self._ticks

    @contextmanager
    def one_file(self, spent: int = 0) -> Iterator[None]:
        self._ticks = round(TIME_LIMIT / POLL_SECONDS) - spent
        self._sharing = True
        try:
            yield
        finally:
            self._sharing = False

    def _reply(self) -> bytes:
        if not self._sharing:
            self._ticks = round(TIME_LIMIT / POLL_SECONDS)
        while self._ticks > 0:
            if self._closed.is_set():
                raise WorkerError("TraceWipe is closing")
            try:
                return self._lines.get(timeout=POLL_SECONDS)
            except queue.Empty:
                self._ticks -= 1
        raise WorkerError(f"stopped after {TIME_LIMIT} seconds, the time "
                          f"limit for one file")

    def call(self, action: str, temp: Path, **details: Any
             ) -> dict[str, Any]:
        request = {"action": action, "temp": str(temp), **details}
        with self._lock:
            finished = False
            try:
                if self._process is None or self._process.poll() is not None:
                    self._stop()
                    self._start()
                process = self._process
                try:
                    process.stdin.write(json.dumps(request).encode() + b"\n")
                    process.stdin.flush()
                    line = self._reply()
                except OSError as e:
                    raise WorkerError("the cleaning process stopped "
                                      "unexpectedly") from e
                if not line.endswith(b"\n"):
                    raise WorkerError(
                        "the cleaning process stopped unexpectedly. The "
                        "file may be damaged, malicious or too large")
                try:
                    reply = json.loads(line)
                except (ValueError, RecursionError) as e:
                    raise WorkerError("the cleaning process sent an "
                                      "invalid reply") from e
                if not isinstance(reply, dict):
                    raise WorkerError("the cleaning process sent an "
                                      "invalid reply")
                finished = "failed" not in reply
                return reply
            finally:
                if not finished:
                    self._stop()

    def ask(self, action: str, temp: Path, **details: Any) -> Any:
        return result(self.call(action, temp, **details))

    def close(self) -> None:
        self._closed.set()
        with self._lock:
            self._stop()
