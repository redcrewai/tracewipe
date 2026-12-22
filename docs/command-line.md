# Command-line tools

TraceWipe has three commands. `tracewipe-detect` reports what an image contains, and `tracewipe-clean` writes a cleaned copy of an image and checks it. `tracewipe-scan` finds every supported file in files and folders, including SVG, PDF, Office and text files, and reports on or cleans each one. The same files can be cleaned in [the web interface](web-interface.md).

Every command, including `tracewipe-web`, lists its options with `--help` and prints its version with `--version`.

## Inspecting an image

```bash
tracewipe-detect IMAGE [IMAGE ...] [--json] [--repo PATH] [--synthid-dir PATH] [--no-tools]
```

| Option | What it does |
| --- | --- |
| `--json` | Prints the full report as JSON, including the complete EXIF, XMP, IPTC and ICC data. |
| `--repo PATH` | Uses another watermarks-remover installation. |
| `--synthid-dir PATH` | Turns on SynthID scoring with a reverse-SynthID installation. See [SynthID scoring](how-it-works.md#synthid-scoring). |
| `--no-tools` | Does not run ExifTool. |

Examples:

```bash
# Report for one image
tracewipe-detect photo.jpg

# Report for several images
tracewipe-detect a.png b.jpg

# Save the full report as JSON
tracewipe-detect photo.jpg --json > report.json
```

The report contains:

- **Verdict**: whether AI or provenance marks were found, and whether identifying metadata was found.
- **[1] Provenance**: C2PA and AI metadata findings, each with a confidence level, and the SynthID score when it is turned on. `[confirmed]` means that the data was found in the file. It does not mean that a C2PA signature was checked or that the record is true.
- **[2-4] Metadata, structure and pixel findings**: one line for each identifying item, such as GPS coordinates, serial numbers, XMP document IDs, appended data or a decoded invisible watermark.
- **JPEG encoder fingerprint** and the map of JPEG segments or PNG chunks.
- **[5] Identity**: the perceptual hashes.

| Exit code | Meaning |
| --- | --- |
| `0` | Every input was inspected, and no AI or provenance marks were found. |
| `1` | Every input was inspected, and AI or provenance marks were found. |
| `2` | At least one input could not be inspected because it is missing, unreadable or too large. |

In the JSON output, `chi2_embed_prob` is the score of a statistical test on the lowest bit of each pixel, from 0 to 1. It is not the probability that the image holds hidden data. Noisy photos can score high too.

Exit code `0` is about AI and provenance marks only. Personal metadata such as GPS coordinates or camera serial numbers can still be there. Check the report, or the `verdict.identifying_metadata` field in the JSON output.

If watermarks-remover cannot be loaded, the report is printed without the provenance section, together with a warning.

## Cleaning an image

```bash
tracewipe-clean IMAGE [-o OUT] [--format same|png|jpeg|webp] [--quality N] [--repo PATH]
```

| Option | Default | What it does |
| --- | --- | --- |
| `-o`, `--output` | `<name>.clean.<ext>` next to the input, with a number added if that name is taken | Sets the output path. Missing folders are created. If the file already exists, the command stops without writing. |
| `--format` | `same` | Sets the output format to `same`, `png`, `jpeg` or `webp`. PNG is lossless. |
| `--quality` | `95` | Sets the JPEG and WebP quality, from 1 to 100. |
| `--repo PATH` | bundled copy | Uses another watermarks-remover installation. |

Examples:

```bash
# Keep the input format (writes photo.clean.jpg)
tracewipe-clean photo.jpg

# Lossless PNG output to a chosen path
tracewipe-clean photo.jpg --format png -o out/photo.png

# Smaller JPEG output
tracewipe-clean render.png --format jpeg --quality 85
```

The command prints the items it removed (`✓`), the items still present (`✗`) and any check that could not run (`?`). [Getting started](getting-started.md#your-first-clean) shows an example.

| Exit code | Meaning |
| --- | --- |
| `0` | Nothing detectable remains in the output, and every installed check ran. |
| `1` | Some items remain, or a check could not run. They are listed under "Still present" or "Not checked". |
| `2` | The arguments are invalid, the input is unreadable or too large, watermarks-remover is not available, the output folder cannot be written to, or the output file already exists. |

The output is written to a temporary file in the destination folder and moved into place only when cleaning succeeds, so a failed run leaves nothing behind.

## Scanning files and folders

```bash
tracewipe-scan PATH [PATH ...] [--no-recursive] [--clean] [-o FOLDER] [--format same|png|jpeg|webp] [--quality N] [--repo PATH]
```

`tracewipe-scan` takes files and folders, and searches each folder and its subfolders. It identifies each file by its content, not its name, and handles every type in [Supported files](supported-files.md), which covers images, SVG drawings, PDF documents, Office documents (`.docx`, `.xlsx`, `.pptx`) and text. A text file is included only when its extension is one of `.txt`, `.md`, `.markdown`, `.csv`, `.tsv`, `.json`, `.xml`, `.html`, `.htm`, `.log`, `.srt`, `.vtt`, `.yaml`, `.yml`, `.ini`, `.tex` or `.rst`, so source code and similar files are left out.

Unsupported and empty files are skipped and counted in the summary. A file skipped for a specific reason, such as a legacy `.doc` file, is listed with the reason.

Without `--clean`, the command only reports what each file contains and writes nothing.

| Option | Default | What it does |
| --- | --- | --- |
| `--no-recursive` | off | Scans only the files directly inside each folder, not its subfolders. |
| `--clean` | off | Writes a cleaned copy of each file to the output folder and inspects the copy again. The original files are never changed. |
| `-o`, `--output-dir` | `output` in the current folder | Sets the folder for cleaned copies. Missing folders are created. Needs `--clean`. |
| `--format` | `same` | With `--clean`, sets the output format for images to `same`, `png`, `jpeg` or `webp`. |
| `--quality` | `95` | With `--clean`, sets the JPEG and WebP quality, from 1 to 100. |
| `--repo PATH` | bundled copy | Uses another watermarks-remover installation. |

Examples:

```bash
# Report on every supported file in a folder and its subfolders
tracewipe-scan photos

# Only the files directly inside the folder
tracewipe-scan photos --no-recursive

# Clean every supported file in two folders into the cleaned folder
tracewipe-scan photos documents --clean -o cleaned
```

If the optional [Stable Diffusion decoder](getting-started.md#stable-diffusion-decoder) is not installed and images were processed, a line after the summary says that this check did not run. It does not change the results or the exit code. `tracewipe-clean` prints the same line.

Each file gets a line that starts with its result, followed by the items found or still present. In a report the results are `[findings]`, `[nothing found]`, `[partly checked]` and `[error]`. With `--clean` they are `[clean]`, `[residual data]`, `[partly checked]` and `[error]`, as described in [the queue](web-interface.md#the-queue). A summary follows the last file:

```text
[findings] photos/2024/IMG_4127.jpg (image)
    - GPS location embedded: 52.37550, 4.88678
    - EXIF software: 17.5.1
    - EXIF camera make: Apple
    - EXIF camera model: iPhone 15 Pro
    - EXIF modification time: 2024:07:14 18:42:09
    - Container: JPEG APP1 segment 'Exif' (234 B)
[findings] photos/render.jpg (image)
    - C2PA manifest
    - [confirmed] JPEG APP11 segment (JUMBF/C2PA common)
    - [confirmed] JPEG APP11: c2pa, C2PA, digitalSourceType, trainedAlgorithmicMedia, algorithmicMedia, c2pa, C2PA, jumb
    - JPEG APP11 segment 'JP' (369 B)
    - Container: JPEG APP11 segment 'JP' (371 B)

Scanned 2 files: 2 with findings.
```

Cleaned copies are saved side by side in the output folder as `<name>.clean.<ext>`, with a number added if that name is taken, so files with the same name in different folders do not replace each other. With `--clean`, files inside the output folder are not scanned, so running the command again does not clean the copies. A file inside the output folder that you name directly is skipped too, and listed with the reason. Without `--clean`, they are scanned like any other file.

| Exit code | Meaning |
| --- | --- |
| `0` | Every file was processed. In a report, nothing was found. With `--clean`, every copy is clean. |
| `1` | Every file was processed. In a report, at least one file has findings or could not be fully inspected. With `--clean`, at least one copy has residual data or is partly checked. |
| `2` | A path does not exist, the arguments are invalid, the output folder cannot be written to, or at least one file could not be processed. |

If watermarks-remover cannot be loaded, a warning is printed and images are checked without the C2PA and AI provenance checks. Images with no other findings are then marked `[partly checked]`, and SVG files fail.
