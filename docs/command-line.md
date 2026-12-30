# Command-line tools

TraceWipe has three commands. `tracewipe-detect` reports what an image contains, and `tracewipe-clean` writes a cleaned copy of an image and checks it. `tracewipe-scan` finds every supported file in files and folders, including SVG, PDF, Office and text files, and reports on or cleans each one. The same files can be cleaned in [the web interface](web-interface.md).

Every command, including `tracewipe-web`, lists its options with `--help` and prints its version with `--version`.

## Output

In a terminal, the commands show what they are working on, then the results with a symbol and a word for each one: `✓` for clean or nothing found, `!` for findings or residual data, `?` for partly checked and `✗` for failed. Set the `NO_COLOR` environment variable to turn the colors off.

When the output goes to a file or another program, it is plain text without colors or progress, so scripts can read it. The sections below show both formats where they differ. The exit codes are the same in both.

Errors and warnings go to the standard error stream and start with `error:` or `warning:`. Ctrl+C stops a command with exit code `130`.

## Inspecting an image

```bash
tracewipe-detect IMAGE [IMAGE ...] [--json] [--repo PATH] [--synthid-dir PATH] [--no-tools]
```

| Option | What it does |
| --- | --- |
| `--json` | Prints the full report as JSON, including the complete EXIF, XMP, IPTC and ICC data. |
| `--repo PATH` | Uses another watermarks-remover installation. |
| `--synthid-dir PATH` | Turns on SynthID scoring with a reverse-SynthID installation. Also needs `--repo`. See [SynthID scoring](how-it-works.md#synthid-scoring). |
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

- **AI or provenance marks** and **Identifying metadata**: whether any were found.
- **Provenance**: C2PA and AI metadata findings, each with a confidence level, and the SynthID score when it is turned on. `[confirmed]` means that the data was found in the file. It does not mean that a C2PA signature was checked or that the record is true.
- **Metadata and pixels**: one line for each identifying item, such as GPS coordinates, serial numbers, XMP document IDs, appended data or a decoded invisible watermark.
- **Structure**: the JPEG encoder fingerprint and the map of JPEG segments or PNG chunks.
- **Identity**: the SHA-256 of the file and the perceptual hashes.
- **Not checked**: checks that failed or covered only part of the image. In plain text, these lines come right after the two results at the top.
- **Not run**: the optional checks that did not run, and why.

In plain text, the same sections are numbered `[1]` for provenance, `[2-4]` for metadata, structure and pixels, and `[5]` for identity.

| Exit code | Meaning |
| --- | --- |
| `0` | Every input was inspected, and no AI or provenance marks were found. |
| `1` | Every input was inspected, and AI or provenance marks were found. |
| `2` | At least one input could not be fully inspected because it is missing, unreadable or too large, because a check failed or covered only part of it, or because watermarks-remover could not be loaded. |

With `--json`, one input gives one report and several inputs give a list with a report for each. An input that could not be inspected has an `error` field. For animations and multi-page images, `pixels.watermark_frames_checked` is the number of frames in which the Stable Diffusion check found no mark. `provenance.has_c2pa` says whether a C2PA record was found, and `provenance.has_ai_metadata` whether the metadata or provenance records name AI. A camera photo can have the first without the second. If c2patool gave no usable answer, `provenance.c2patool_error` has the reason.

In the JSON output, `unchecked` lists the checks that failed or covered only part of the image. It is empty when all of them finished. `pixels.invisible_watermark` holds the share of bits, from 0 to 1, that matched each known watermark. About 0.5 is expected by chance.

Exit code `0` is about AI and provenance marks only. Personal metadata such as GPS coordinates or camera serial numbers can still be there. Check the report, or the `verdict.identifying_metadata` field in the JSON output.

If watermarks-remover cannot be loaded, the report is printed without the provenance findings, together with a warning. AI or provenance marks are then shown as not fully checked, unless another check found some.

## Cleaning an image

```bash
tracewipe-clean IMAGE [-o FILE] [--format same|png|jpeg|webp] [--quality N] [--repo PATH]
```

| Option | Default | What it does |
| --- | --- | --- |
| `-o`, `--output` | `<name>.clean.<ext>` next to the input, with a number added if that name is taken | Sets the output path. Missing folders are created. If the file already exists, the command stops without writing. |
| `--format` | `same` | Sets the output format to `same`, `png`, `jpeg` or `webp`. PNG is lossless. JPEG and WebP images are compressed again. |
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

Cleaning also removes author, copyright, C2PA and AI provenance information. Keep the original if you need it, and read [Responsible use](responsible-use.md).

The command lists the items it removed, the items still present and any check that could not run. In plain text they are marked `✓`, `✗` and `?`. [Getting started](getting-started.md#your-first-clean) shows an example.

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

Unsupported and empty files are skipped and counted in the summary. A skipped file is listed with the reason when you name it directly, when it is a photo or video format that TraceWipe cannot read, such as HEIC, camera raw or MP4, or when there is a specific reason, such as a legacy `.doc` file. Damaged files and folders that cannot be opened are listed as errors.

Without `--clean`, the command only reports what each file contains and writes nothing.

| Option | Default | What it does |
| --- | --- | --- |
| `--no-recursive` | off | Scans only the files directly inside each folder, not its subfolders. |
| `--clean` | off | Writes a cleaned copy of each file to the output folder and inspects the copy again. The original files are never changed. |
| `-o`, `--output-dir` | `output` in the current folder | Sets the folder for cleaned copies. Missing folders are created. Needs `--clean`. |
| `--format` | `same` | With `--clean`, sets the output format for images to `same`, `png`, `jpeg` or `webp`. |
| `--quality` | `95` | With `--clean`, sets the JPEG and WebP quality, from 1 to 100. Without `--clean`, a warning says that `--format` and `--quality` are not used. |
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

In a terminal, the command counts the supported files first, shows its progress, and lists the results when it is done:

```text
TraceWipe 1.2.0  scan

  Found 4 supported files in photos

  ✓ Clean           IMG_4127.jpg   6 items removed
                      removed: GPS location embedded: 52.37550, 4.88678
                      removed: EXIF software: 17.5.1
                      removed: EXIF camera make: Apple
                      removed: EXIF camera model: iPhone 15 Pro
                      removed: EXIF modification time: 2024:07:14 18:42:09
                      removed: Container: JPEG APP1 segment 'Exif' (234 B)
  ! Residual data   logo.svg       3 items removed
                      still present: Editor or custom data: data-x
                      removed: svg <metadata> present
                      removed: Metadata element: metadata
                      removed: Comment: Generator: Adobe Illustrator
  ✓ Clean           notes.txt      1 item removed
                      removed: 1 × hidden character ZERO WIDTH SPACE (U+200B)
  ✓ Clean           plain.png      nothing to remove

  Cleaned 4 files: 3 clean, 1 with residual data.
  Saved to /home/jane/output
  Not checked or not removable here: invisible pixel watermarks, such as SynthID, and the perceptual hash.
```

If you stop it with Ctrl+C, it lists the files it finished. Their cleaned copies stay in the output folder.

If the optional [Stable Diffusion decoder](getting-started.md#stable-diffusion-decoder) is not installed and images were processed, a line after the summary says that this check did not run. It does not change the results or the exit code. `tracewipe-clean` prints the same line.

In plain text, each file gets a line that starts with its result, followed by the items found or still present and, with `--clean`, any notes and each item that was removed, and appears as soon as the file is done. In a report the results are `[findings]`, `[nothing found]`, `[partly checked]` and `[error]`. With `--clean` they are `[clean]`, `[residual data]`, `[partly checked]` and `[error]`, as described in [the queue](web-interface.md#the-queue). A summary follows the last file:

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
    - Container: JPEG APP11 segment 'JP' (371 B)

Scanned 2 files: 2 with findings.
Not checked or not removable here: invisible pixel watermarks, such as SynthID, and the perceptual hash.
```

Cleaned copies are saved side by side in the output folder as `<name>.clean.<ext>`, with a number added if that name is taken, so files with the same name in different folders do not replace each other. With `--clean`, files inside the output folder are not scanned, so running the command again does not clean the copies. A file inside the output folder that you name directly is skipped too, and listed with the reason. A folder that is the output folder or inside it is refused with exit code 2. Without `--clean`, they are scanned like any other file.

| Exit code | Meaning |
| --- | --- |
| `0` | Every supported file was processed, and no skipped file is listed. In a report, nothing was found. With `--clean`, every copy is clean. |
| `1` | No errors. In a report, at least one file has findings or could not be fully inspected. With `--clean`, at least one copy has residual data or is partly checked. A skipped file that is listed also gives this code, unless it is inside the output folder. |
| `2` | A path does not exist, the arguments are invalid, the output folder cannot be written to, or at least one file or folder could not be opened or processed. |

If watermarks-remover cannot be loaded, a warning is printed and images are checked without the C2PA and AI provenance checks. Images with no other findings are then marked `[partly checked]`, and SVG files fail.
