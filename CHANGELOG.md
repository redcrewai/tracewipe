# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [1.1.1] - 2026-12-23

### Fixed

- Uploaded files no longer stay on disk after the web interface ends without Ctrl+C, for example when its window is closed. They are now kept in TraceWipe's own working folder and deleted at the next start. Earlier versions left them in the `gradio` folder inside the system's temporary folder. If you used the web interface before, check that folder and delete any files of yours.

### Added

- A limit of about 2 GB on the web interface's working folder. When it is full, the previews of the oldest results are deleted first. New files are refused only if that is not enough.
- A limit of 20 waiting requests in the web interface.
- `tracewipe-scan` and `tracewipe-clean` say when the Stable Diffusion watermark check did not run because its optional decoder is not installed.
- An automatic check of every installed dependency for known vulnerabilities, on each push and once a week.

### Changed

- The RedCrew logo, the TraceWipe icon and the description in the web interface share the same left edge.
- The RedCrew logo in the web interface uses heavier lines and brighter dark mode colors, so it stays clear at its small size.
- `SECURITY.md` states that the separate cleaning process is not a sandbox.
- The user guide explains what a clean result covers, how often the Stable Diffusion watermark check misses a mark, that C2PA records are not verified, and what `chi2_embed_prob` means.

## [1.1.0] - 2026-12-21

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

### Changed since 1.0.1

- Each file is opened in a separate process, limited to 5 minutes and 6 GB of memory. A damaged or malicious file no longer stops the web interface or a scan.
- The web interface refuses requests from other websites and cannot be shown inside another site's page. When it listens on a network address, it asks for a password that is new at each start.
- Only JPEG, PNG, WebP, GIF, TIFF and BMP images are opened. EPS, WMF and other formats are refused, also when renamed.
- More hidden data is removed from PDF, Office and SVG files. Data that is kept because a document may need it is reported, so some files that were shown as clean now show residual data.

[1.1.1]: https://github.com/redcrewai/tracewipe/releases/tag/v1.1.1
[1.1.0]: https://github.com/redcrewai/tracewipe/releases/tag/v1.1.0
