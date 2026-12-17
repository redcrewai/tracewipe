# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- `tracewipe-scan --clean` no longer cleans a file inside the output folder when that file is named directly. It is skipped and listed with the reason.

## [1.0.0] - 2026-12-17

### Added

- Cleaning and verification for images, SVG drawings, PDF documents, Office documents (`.docx`, `.xlsx`, `.pptx`) and plain text. Every cleaned file is inspected again, and each finding is reported as removed, still present or not checked.
- A web interface with a Files tab, image pasting, a Paste text tab, a queue of results, a before and after view, and dark and light mode.
- An output folder that can be changed in the web interface, by typing a path or with a folder dialog. It can be changed only when the interface listens on this computer.
- `tracewipe-detect` for a full report of an image's metadata, provenance marks, file structure and fingerprints, with JSON output.
- `tracewipe-clean` for cleaning an image from the command line.
- `tracewipe-scan` for finding every supported file in files and folders, including subfolders unless `--no-recursive` is given. It reports what each file contains, or with `--clean` writes cleaned copies to an output folder and checks them.
- Bundled watermarks-remover modules for C2PA and AI provenance checks and SVG cleaning.
- Optional Stable Diffusion watermark decoding and SynthID scoring.
- A user guide in `docs/`.

[Unreleased]: https://github.com/redcrewai/tracewipe/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/redcrewai/tracewipe/releases/tag/v1.0.0
