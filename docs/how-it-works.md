# How it works

## Cleaning an image

The web interface and `tracewipe-clean` clean images in the same three steps.

1. **Rebuild.** The image is decoded to raw pixels and written to a new file. The EXIF orientation is applied first, transparency keys become an alpha channel, and an embedded ICC profile is converted to sRGB and then dropped. Only pixel data is carried over. JPEG output uses standard quantization tables, which replaces the original encoder's fingerprint.
2. **Strip.** watermarks-remover's format-aware cleaner removes any remaining C2PA and JUMBF blocks, JPEG APPn segments and PNG chunks. If this step fails, the rebuilt file from step 1 is used and the result notes the failure.
3. **Verify.** The original and the output are both inspected, and the findings are compared. The output's container structure is checked too, and any chunk, segment, extension, tag or trailing data other than pixel and color data is reported.

## Checking every result

Every cleaned file, of any type, is inspected again after it is written. The checks are separate from the cleaning step. For PDF files every object is checked, and for Office files every part. Identity values found in the original, such as author names and document IDs, are searched for in the output.

Each finding is reported as removed, still present or not checked.

## Separate cleaning process

The web interface and the command-line tools open files in a separate process. If a damaged or malicious file crashes it, uses too much memory or takes too long, only that file fails, and a new process handles the next one.

- One file can take up to 5 minutes and 6 GB of memory, including the programs it starts, such as ExifTool. On Linux, the memory limit applies to each program separately. macOS does not enforce it.
- One process handles several files, and is replaced after any failure.
- The process has the same rights as you. The limits contain crashes and hangs, but they are not a sandbox against a file that takes control of it.

Pasted text is cleaned in the web interface itself.

`tracewipe-scan` applies the limit to each file, not to the whole folder. A folder with many files that reach the limit takes a long time to finish, so scan files from an unknown source in small groups.

## What is inspected in an image

| Layer | Checks |
| --- | --- |
| Provenance | C2PA and JUMBF manifests, IPTC `digitalSourceType`, AI generator markers in XMP, EXIF and PNG text |
| Metadata | EXIF (camera make and model, serial numbers, GPS, timestamps, software, MakerNote), XMP (document and instance IDs, edit history, creator tool), IPTC (by-line, copyright, location), the ICC profile, PNG text chunks, JPEG comments, Photoshop IRB blocks, embedded EXIF thumbnails |
| Structure | The map of JPEG segments and PNG chunks, non-standard segments and chunks, data appended after the end of the image, the JPEG quantization-table fingerprint and the estimated quality |
| Pixels | The Stable Diffusion and SDXL invisible watermark (optional), LSB steganography statistics, a SynthID score (optional) |
| Identity | SHA-256 of the file and of the pixel data, and perceptual hashes (aHash and dHash) |

## watermarks-remover

C2PA and AI provenance detection, the strip step above and SVG cleaning come from [watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover). The modules TraceWipe needs are bundled in `src/tracewipe/_vendor/watermarks_remover/`. [VENDORED.md](../src/tracewipe/_vendor/watermarks_remover/VENDORED.md) records the bundled version and how to update it.

To use another installation, pass `--repo PATH` to any command or set the `WATERMARKS_REMOVER_DIR` environment variable. The path can be a watermarks-remover repository, whose modules are loaded from `service/scripts/`, or a folder that contains `image_meta.py`.

## SynthID scoring

`tracewipe-detect` can score SynthID with a reverse-SynthID installation, passed with `--synthid-dir`. This also needs a complete watermarks-remover repository, passed with `--repo`. The watermarks-remover documentation explains the setup. Cleaning never scores images.
