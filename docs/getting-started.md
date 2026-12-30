# Getting started

## Install

TraceWipe needs Python 3.12 or newer and runs on Windows, macOS and Linux. Install it into a virtual environment:

```bash
python -m venv .venv
.venv/bin/python -m pip install tracewipe
```

On Windows, use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.

On Debian and Ubuntu, install the venv module first with `sudo apt install python3-venv`, and create the environment with `python3 -m venv .venv`.

Installing adds the `tracewipe-web`, `tracewipe-detect`, `tracewipe-clean` and `tracewipe-scan` commands to the environment. The examples in these pages use them directly, so activate the environment first:

```bash
source .venv/bin/activate
```

On Windows, run `.venv\Scripts\Activate.ps1` in PowerShell or `.venv\Scripts\activate.bat` in Command Prompt. If PowerShell blocks the script, use Command Prompt instead.

Without activating it, run them from `.venv/bin/` (on Windows, `.venv\Scripts\`), or use `python -m tracewipe.webui`, `python -m tracewipe.detect`, `python -m tracewipe.clean_image` and `python -m tracewipe.scan`.

Check that the installation worked:

```bash
tracewipe-detect --help
```

## Optional components

TraceWipe works without any of these. Each one adds a check.

| Component | What it adds | How to install it |
| --- | --- | --- |
| Stable Diffusion decoder | Recognizes the invisible watermark that Stable Diffusion, SDXL and FLUX software can add to images | See [below](#stable-diffusion-decoder) |
| ExifTool | More metadata checks and a final metadata removal pass | See [below](#exiftool) |
| c2patool | More C2PA manifest checks | Install `c2patool` and make it available on `PATH` |
| reverse-SynthID | SynthID scoring in `tracewipe-detect` | See [SynthID scoring](how-it-works.md#synthid-scoring) |

### Stable Diffusion decoder

Install the `sd` extra, then the `invisible-watermark` package on its own:

```bash
.venv/bin/python -m pip install "tracewipe[sd]"
.venv/bin/python -m pip install --no-deps invisible-watermark==0.2.0
```

`--no-deps` skips PyTorch and OpenCV, which the decoder does not need. Images smaller than 256 × 256 pixels are below the decoder's minimum and are not checked for this watermark.

A decoded mark is reliable, because random image content is very unlikely to match the whole message. A mark reported as likely matched at least 85% of the bits, or 75% for the longer mark of the original Stable Diffusion. The reverse is not true. The decoder often cannot recover the mark from smooth, photo-like images, even right after it was added, so finding nothing does not show that an image is unmarked.

### ExifTool

ExifTool is a separate program, so installing TraceWipe does not install it. Install it with your system's package manager:

| System | Command |
| --- | --- |
| Windows | `winget install --id OliverBetz.ExifTool --exact` |
| macOS | `brew install exiftool` |
| Debian and Ubuntu | `sudo apt install libimage-exiftool-perl` |

Open a new terminal and check that it runs:

```bash
exiftool -ver
```

Restart `tracewipe-web` after installing it, so that it sees the updated `PATH`.

## Your first clean

Start the web interface:

```bash
tracewipe-web
```

It opens in your browser at <http://127.0.0.1:8765/>. Sign in with the user name `tracewipe` and the password shown in the terminal. Drop a file onto the **Files** tab, and the result appears on the right. The cleaned file is saved to the folder shown under **Output folder**, which is `output` inside the folder you started from until you change it. [The web interface](web-interface.md) explains each part of the page.

To clean an image from the command line instead:

```bash
tracewipe-clean photo.jpg
```

This writes `photo.clean.jpg` next to the original and lists what was removed. For an AI-generated image with a C2PA manifest, the output looks like this:

```text
TraceWipe 1.2.0  clean

  ✓ Clean   photo.jpg   1,654 B to 667 B
  Saved to photo.clean.jpg

  Removed         C2PA manifest
                  [confirmed] JPEG APP11 segment (JUMBF/C2PA common)
                  [confirmed] JPEG APP11: c2pa, C2PA, digitalSourceType, trainedAlgorithmicMedia,
                  algorithmicMedia, c2pa, C2PA, jumb
                  Container: JPEG APP11 segment 'JP' (371 B)
  Still present   nothing detectable

  Not run: the Stable Diffusion watermark check. Its optional decoder is not installed.
  Not checked or not removable here: invisible pixel watermarks, such as SynthID, and the perceptual hash.
```

The original file is never changed.

To check every supported file in a folder and its subfolders, use `tracewipe-scan`. It reports what each file contains and writes nothing unless you add `--clean`. See [Scanning files and folders](command-line.md#scanning-files-and-folders).

## What to do next

If the result says something is still present, read the list under **Still present**. [Supported files](supported-files.md) says which items TraceWipe keeps on purpose, such as document text or attachments.

If the result is **Partly checked**, part of the file could not be inspected, for example an embedded image in a format TraceWipe does not read. Check that part yourself before you share the file. If the result says that only the first page or frame is in the copy, keep the original.

Before you rely on a clean result, read [Limitations](limitations.md). TraceWipe removes the data stored around the content. It does not remove watermarks hidden in an image's pixels.
