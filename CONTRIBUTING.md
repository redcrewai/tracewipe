# Contributing to TraceWipe

TraceWipe is maintained by the RedCrew team. Report bugs, data TraceWipe misses and feature requests as issues. Pull requests are not accepted. If you have a fix in mind, describe it in an issue.

## Ways to help

### Report a bug

Open an issue with the **Bug report** form. Include the TraceWipe version (`python -m pip show tracewipe`), your operating system and Python version, the steps or command that show the problem, and what you expected to happen.

### Report a missed finding

If TraceWipe misses identifying data in a file, or reports a cleaned file as clean while it still holds such data, open an issue with the **Missed finding** form. Say which tool shows the data, for example `exiftool -a -G1 photo.jpg`, and share a small file built to reproduce it instead of a real one.

If a cleaned file is reported as clean while it still holds a type of data that TraceWipe says it removes, report it privately as described in [`SECURITY.md`](SECURITY.md).

### Suggest a feature

Open an issue with the **Feature request** form. For a new file type or a new kind of metadata, say where the data is stored in the file and what it can reveal.

## Running from source

Running the tests on the latest code helps confirm a bug before you report it.

```bash
git clone https://github.com/redcrewai/tracewipe.git
cd tracewipe
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
```

On Windows, use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.

On Debian and Ubuntu, install the venv module first with `sudo apt install python3-venv`, and create the environment with `python3 -m venv .venv`.

To run one test file, pass its path:

```bash
.venv/bin/python -m pytest tests/test_scan.py
```

## Project structure

| Path | What it holds |
| --- | --- |
| `src/tracewipe/webui.py` | The Gradio web interface |
| `src/tracewipe/pipeline.py` | Input type detection, cleaning and verification for every supported type |
| `src/tracewipe/detect.py` | Image inspection and the `tracewipe-detect` command |
| `src/tracewipe/clean_image.py` | Image cleaning and the `tracewipe-clean` command |
| `src/tracewipe/scan.py` | The `tracewipe-scan` command |
| `src/tracewipe/terminal.py` | The terminal output and options shared by all commands |
| `src/tracewipe/documents.py` | PDF, Office and text inspection and cleaning |
| `src/tracewipe/svg.py` | SVG detection, inspection and cleaning |
| `src/tracewipe/containers.py` | Structure parsers for JPEG, PNG, GIF, WebP, TIFF and BMP |
| `src/tracewipe/_vendor/watermarks_remover/` | Bundled watermarks-remover modules |
| `src/tracewipe/fonts/` | Bundled web interface fonts and their licenses |
| `src/tracewipe/static/` | The web interface's browser tab icon |
| `assets/` | Logos, the README banner and the GitHub social preview |
| `tests/` | The test suite. `tests/samples.py` builds the sample files the tests use. |
| `docs/` | The user guide |

## License

TraceWipe is released under the [Apache License 2.0](LICENSE).

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).
