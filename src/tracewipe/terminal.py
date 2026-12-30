import argparse
import functools
import io
import os
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import NoReturn, TextIO
from rich.console import Console, Group
from rich.padding import Padding
from rich.progress import BarColumn, Progress, ProgressColumn, Task
from rich.table import Column, Table
from rich.text import Text
from tracewipe import __version__

ACCENT = "#c4a44a"
STATES = {"clean": ("\u2713", "green", "Clean"),
          "none": ("\u2713", "green", "Nothing found"),
          "findings": ("!", "yellow", "Findings"),
          "residual": ("!", "yellow", "Residual data"),
          "partial": ("?", "yellow", "Partly checked"),
          "error": ("\u2717", "red", "Failed"),
          "skipped": ("-", "dim", "Skipped")}
MAX_LINES = 1000
MAX_LINE = 500
MORE_RE = re.compile(r"and ([\d,]+) more")
UNSAFE_OUTPUT_RE = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def use_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def printable(text: str) -> str:
    return UNSAFE_OUTPUT_RE.sub(
        lambda m: (f"\\x{ord(m[0]):02x}" if m[0] < "\u0100"
                   else f"\\u{ord(m[0]):04x}"), text)


def emit(text: str = "", file: TextIO | None = None) -> None:
    body = text.lstrip("\n")
    print("\n" * (len(text) - len(body)) + printable(body), file=file,
          flush=True)


def warn(message: str) -> None:
    emit(f"warning: {message}", file=sys.stderr)


def fail(message: str) -> int:
    emit(f"error: {message}", file=sys.stderr)
    return 2


def interruptible(main: Callable[[], int]) -> Callable[[], int]:
    @functools.wraps(main)
    def run() -> int:
        try:
            return main()
        except KeyboardInterrupt:
            emit("stopped", file=sys.stderr)
            return 130

    return run


def shortened(lines: list[str]) -> list[str]:
    shown = [line if len(line) <= MAX_LINE else line[:MAX_LINE - 1] + "\u2026"
             for line in lines[:MAX_LINES]]
    more = len(lines) - len(shown)
    return shown + ([f"and {more:,} more"] if more else [])


def count_lines(lines: list[str]) -> int:
    more = MORE_RE.fullmatch(lines[-1]) if len(lines) > MAX_LINES else None
    return (len(lines) - 1 + int(more[1].replace(",", "")) if more
            else len(lines))


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        fail(message)
        self.exit(2, f"Run {self.prog} --help to see the options.\n")

    def add_common(self) -> None:
        self.add_argument("--repo", metavar="PATH",
                          help="use a watermarks-remover installation "
                               "instead of the bundled copy")
        self.add_argument("--version", action="version",
                          version=f"%(prog)s {__version__}",
                          help="show the version and exit")


def whole_number(low: int, high: int) -> Callable[[str], int]:
    def parse(value: str) -> int:
        if not re.fullmatch(r"-?[0-9]{1,9}", value) or not (
                low <= int(value) <= high):
            raise argparse.ArgumentTypeError(
                f"must be a whole number between {low} and {high}")
        return int(value)

    return parse


@dataclass
class Row:
    state: str
    name: str
    detail: str = ""
    items: list[str] = field(default_factory=list)


def safe(text: str, style: str = "") -> Text:
    return Text(printable(text), style=style, overflow="fold")


class _Words(ProgressColumn):
    def __init__(self, words: Callable[[Task], str],
                 column: Column | None = None) -> None:
        self.words = words
        super().__init__(column)

    def render(self, task: Task) -> Text:
        text = safe(self.words(task))
        text.overflow = "ellipsis"
        return text


class Screen:
    def __init__(self) -> None:
        self.console = Console(force_terminal=True, highlight=False,
                               markup=False, emoji=False)

    def title(self, command: str) -> None:
        self.console.print()
        self.console.print(Text.assemble(
            ("TraceWipe", f"bold {ACCENT}"), f" {__version__}  {command}"))
        self.console.print()

    def line(self, text: str = "", style: str = "") -> None:
        self.console.print(Padding(safe(text, style), (0, 0, 0, 2)))

    def results(self, rows: list[Row]) -> None:
        table = Table.grid(padding=(0, 3, 0, 0))
        table.add_column(no_wrap=True)
        table.add_column(overflow="fold")
        table.add_column(no_wrap=True)
        for row in rows:
            symbol, style, word = STATES[row.state]
            table.add_row(
                Text(f"{symbol} {word}", style=style),
                Group(safe(row.name), *(
                    Padding(safe(item, "dim"), (0, 0, 0, 2))
                    for item in row.items)),
                safe(row.detail, "dim"))
        self.console.print(Padding(table, (0, 0, 0, 2)))

    def facts(self, facts: list[tuple[str, list[str]]]) -> None:
        table = Table.grid(padding=(0, 3, 0, 0))
        table.add_column(no_wrap=True, style="bold")
        table.add_column(overflow="fold")
        for label, values in facts:
            if values:
                table.add_row(label, Group(*map(safe, values)))
        self.console.print(Padding(table, (0, 0, 0, 2)))

    @contextmanager
    def busy(self, text: str) -> Iterator[None]:
        with self.console.status(safe(text), spinner="line",
                                 spinner_style=ACCENT):
            yield

    @contextmanager
    def progress(self, label: str,
                 total: int) -> Iterator[Callable[[str], None]]:
        if total == 1:
            with self.console.status(label, spinner="line",
                                     spinner_style=ACCENT) as status:
                yield lambda name: status.update(safe(f"{label} {name}"))
            return
        columns = (
            _Words(lambda task: f"  {label}", Column(no_wrap=True)),
            BarColumn(bar_width=24, complete_style=ACCENT,
                      finished_style=ACCENT),
            _Words(lambda task: f"{min(int(task.completed) + 1, total)} "
                                f"of {total}", Column(no_wrap=True)),
            _Words(lambda task: str(task.fields["name"]),
                   Column(no_wrap=True, ratio=1)))
        with Progress(*columns, console=self.console, transient=True,
                      expand=True) as bar:
            task = bar.add_task("", total=total, name="")
            started = 0

            def step(name: str) -> None:
                nonlocal started
                bar.update(task, completed=started, name=name, refresh=True)
                started += 1

            yield step


def open_screen() -> Screen | None:
    if not sys.stdout.isatty() or os.environ.get("TERM") in (
            "dumb", "unknown"):
        return None
    return Screen()
