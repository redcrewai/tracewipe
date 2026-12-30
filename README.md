<p align="center">
  <a href="https://redcrew.ai"><img alt="TraceWipe by RedCrew. Removes metadata and hidden traces from images, documents and text." src="https://raw.githubusercontent.com/redcrewai/tracewipe/main/assets/tracewipe-banner.png" width="100%"></a>
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-6b1d1f">
  <a href="https://github.com/redcrewai/tracewipe/blob/main/LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-c4a44a"></a>
  <a href="https://redcrew.ai"><img alt="Website: redcrew.ai" src="https://img.shields.io/badge/website-redcrew.ai-b2393c"></a>
  <a href="https://docs.redcrew.ai/tracewipe/"><img alt="Docs: docs.redcrew.ai" src="https://img.shields.io/badge/docs-docs.redcrew.ai-6b1d1f"></a>
</p>

# TraceWipe

TraceWipe finds and removes information that can identify a file or reveal where it came from, such as metadata, C2PA and AI provenance records, hidden characters and encoder fingerprints. It works on images, SVG drawings, PDF documents, Microsoft Office files and plain text.

The original file is never changed. TraceWipe writes a cleaned copy and then opens and inspects that copy again from scratch. For documents, the inspection looks for the same kinds of data that cleaning removes, so both can miss a kind that TraceWipe does not know. The result lists what was removed, what can still be detected and anything it could not inspect.

Everything runs on your computer. TraceWipe sends nothing over the network by default.

## What files give away

A photo can hold the GPS position where it was taken and the serial number of the camera. A Word document keeps the names of the people who edited it, and when. An AI-generated image can carry a C2PA record that names the tool that made it and can also hold names, edit history and device details. Copied text can contain invisible zero-width characters that show where it came from.

TraceWipe removes data stored around the content. It does not remove watermarks hidden in an image's pixels, such as SynthID. A clean result means TraceWipe found nothing it can detect, not that the file cannot be traced. [Limitations](https://docs.redcrew.ai/tracewipe/limitations/) explains what it cannot see.

## Intended use

TraceWipe helps you protect your privacy before you share a file. It removes details you may not want to pass on, such as where a photo was taken, which device took it, who edited a document and hidden characters in text.

Use it on files you own or have permission to change.

### Responsible use

TraceWipe also removes author, copyright and AI provenance information. For your own files, that is your choice. For other people's work, get permission first. Do not use TraceWipe to pass off someone else's work as your own, or to hide AI use where disclosure is required.

[Responsible use](https://docs.redcrew.ai/tracewipe/responsible-use/) has more detail, including legal considerations.

## Install

TraceWipe needs Python 3.12 or newer.

```bash
python -m venv .venv
.venv/bin/python -m pip install tracewipe
```

On Windows, use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.

On Debian and Ubuntu, install the venv module first with `sudo apt install python3-venv`, and create the environment with `python3 -m venv .venv`.

## Quick start

The TraceWipe commands are installed in the virtual environment, so activate it first:

```bash
source .venv/bin/activate
```

On Windows, run `.venv\Scripts\Activate.ps1` in PowerShell or `.venv\Scripts\activate.bat` in Command Prompt. If PowerShell blocks the script, use Command Prompt instead.

Start the web interface, which opens in your browser at <http://127.0.0.1:8765/>:

```bash
tracewipe-web
```

Sign in with the user name and password printed when the server starts. The interface accepts connections from this computer only, unless you choose another address with `--host`. The connection is not encrypted, so use another address only on a network you trust. See [Privacy and network use](https://docs.redcrew.ai/tracewipe/privacy/).

Inspect an image from the command line:

```bash
tracewipe-detect photo.jpg
```

Write a cleaned copy of an image, `photo.clean.jpg`, and check it:

```bash
tracewipe-clean photo.jpg
```

Report on every supported file in a folder and its subfolders. Add `--clean` to write cleaned copies to `output`:

```bash
tracewipe-scan photos
```

## Results

Every cleaned file gets one of four results.

| Result | What it means |
| --- | --- |
| ✅ Clean | Nothing detectable was found in the copy, and every installed check ran. Optional checks that are not installed and the parts listed as "Not checked" in [Supported files](https://docs.redcrew.ai/tracewipe/supported-files/) are not covered. |
| ❔ Partly checked | Nothing detectable remains in the parts that were inspected, but some content could not be inspected. |
| ⚠ Residual data | Some items can still be detected in the cleaned file. |
| ❌ Failed | The file could not be processed. The reason is shown. |

`tracewipe-clean` and `tracewipe-scan` exit with code `0` when nothing was found, `1` when something was found or could not be inspected, and `2` on an error, so they can be used in scripts. [Command-line tools](https://docs.redcrew.ai/tracewipe/command-line/) lists the exit codes of each command.

## Documentation

The guide is published at [docs.redcrew.ai](https://docs.redcrew.ai/tracewipe/). Its source is in the repository's [`docs/`](https://github.com/redcrewai/tracewipe/tree/main/docs) folder.

- [Getting started](https://docs.redcrew.ai/tracewipe/getting-started/)
- [The web interface](https://docs.redcrew.ai/tracewipe/web-interface/)
- [Supported files](https://docs.redcrew.ai/tracewipe/supported-files/)
- [Command-line tools](https://docs.redcrew.ai/tracewipe/command-line/)
- [How it works](https://docs.redcrew.ai/tracewipe/how-it-works/)
- [Privacy and network use](https://docs.redcrew.ai/tracewipe/privacy/)
- [Limitations](https://docs.redcrew.ai/tracewipe/limitations/)

## Contributing and security

Open an issue for bugs, for data TraceWipe misses and for feature requests, as described in [`CONTRIBUTING.md`](https://github.com/redcrewai/tracewipe/blob/main/CONTRIBUTING.md). Report security problems privately, as described in [`SECURITY.md`](https://github.com/redcrewai/tracewipe/blob/main/SECURITY.md). [`CHANGELOG.md`](https://github.com/redcrewai/tracewipe/blob/main/CHANGELOG.md) lists the changes in each version.

## License

Copyright 2026 RedCrew LLC. Released under the [Apache License 2.0](https://github.com/redcrewai/tracewipe/blob/main/LICENSE). See [`NOTICE`](https://github.com/redcrewai/tracewipe/blob/main/NOTICE) for the attribution notice.

TraceWipe includes code from [watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover) by Guillaume Meyer and contributors, licensed under the MIT License. See [`THIRD_PARTY_NOTICES.md`](https://github.com/redcrewai/tracewipe/blob/main/THIRD_PARTY_NOTICES.md) for details.

All product names and trademarks are the property of their owners. TraceWipe is not affiliated with or endorsed by them.
