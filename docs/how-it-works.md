# How it works

## Cleaning an image

The web interface and `tracewipe-clean` clean images in the same three steps.

1. **Rebuild.** The image is decoded to raw pixels and written to a new file. The EXIF orientation is applied first, transparency keys become an alpha channel, and an embedded ICC profile is converted to sRGB and then dropped. Only pixel data is carried over. JPEG output uses standard quantization tables, which replaces the original encoder's fingerprint.
2. **Strip.** watermarks-remover's format-aware cleaner removes any remaining C2PA and JUMBF blocks, JPEG APPn segments and PNG chunks. If this step fails, the rebuilt file from step 1 is used and the result notes the failure.
3. **Verify.** The original and the output are both inspected, and the findings are compared. The output's container structure is checked too, and any chunk, segment, extension, tag or trailing data other than pixel and color data is reported. In animated WebP files, this includes the data inside each frame.

## Checking every result

Every cleaned file, of any type, is inspected again after it is written. The copy is opened and inspected from scratch. For documents, the inspection looks for the same kinds of data that cleaning removes, so both can miss a kind that TraceWipe does not know. For PDF files every object is checked, and for Office files every part. Identity values found in the original, such as author names and document IDs, are searched for in the output.

Each finding is reported as removed, still present or not checked.

## Separate cleaning process

The web interface and the command-line tools open files in a separate process. If a damaged or malicious file crashes it, uses too much memory or takes too long, only that file fails, and a new process handles the next one.

- One file can take up to 5 minutes and 6 GB of memory, including the programs it starts, such as ExifTool. On Linux, the memory limit applies to each program separately. macOS does not enforce it.
- A report lists up to 1,000 lines of each kind for one file, and then says how many more there are.
- One process handles several files, and is replaced after any failure.
- The process has the same rights as you. The limits contain crashes and hangs, but they are not a sandbox against a file that takes control of it.

Pasted text is cleaned in the web interface itself.

`tracewipe-scan` applies the limit to each file, not to the whole folder. A folder with many files that reach the limit takes a long time to finish, so scan files from an unknown source in small groups.

## What is inspected in an image

A C2PA manifest is reported when the file has a complete C2PA record in the place its format uses for it, or when c2patool finds one. Complete means that the record is not cut off and holds at least one manifest. Its signature is not checked. Damaged records and text that only mentions C2PA are not counted as a manifest.

| Layer | Checks |
| --- | --- |
| Provenance | C2PA and JUMBF manifests, IPTC `digitalSourceType`, AI generator markers in XMP, IPTC, EXIF and PNG text. An IPTC source type such as `digitalCapture`, which stands for a camera photo, does not count. Names that are also ordinary words, such as Gemini, Claude or Flux, count only in a software field or in a phrase such as "Created with Gemini". In a title, caption, comment or keyword, the name of an AI company or product counts only in such a phrase or when nothing else is there. Text fields with general names, such as `prompt` or `workflow`, count only when they hold generator settings. |
| Metadata | EXIF (camera make and model, serial numbers, GPS, timestamps, software, MakerNote), XMP (GPS, creator, copyright, owner, title, description, serial numbers, document and instance IDs, edit history, creator tool), IPTC (by-line, copyright, location), the ICC profile, PNG text chunks, JPEG comments, Photoshop IRB blocks, embedded EXIF thumbnails |
| Structure | The map of JPEG segments and PNG chunks, non-standard segments and chunks, data appended after the end of the image, the JPEG quantization-table fingerprint and the estimated quality |
| Pixels | The invisible watermarks of Stable Diffusion, Stable Diffusion 2, SDXL and FLUX (optional), also in later frames up to a [limit](supported-files.md#limits), a SynthID score (optional) |
| Identity | SHA-256 of the file and of the pixel data, and perceptual hashes (aHash and dHash) |

## watermarks-remover

C2PA and AI provenance detection, the strip step above and SVG cleaning come from [watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover). The modules TraceWipe needs are bundled in `src/tracewipe/_vendor/watermarks_remover/`. [VENDORED.md](../src/tracewipe/_vendor/watermarks_remover/VENDORED.md) records the bundled version and how to update it.

To use another installation, pass `--repo PATH` to any command or set the `WATERMARKS_REMOVER_DIR` environment variable. The path can be a watermarks-remover repository, whose modules are loaded from `service/scripts/`, or a folder that contains `image_meta.py`.

## SynthID scoring

`tracewipe-detect` can score SynthID with a reverse-SynthID installation, passed with `--synthid-dir`. This also needs a complete watermarks-remover repository, passed with `--repo`. The watermarks-remover documentation explains the setup. reverse-SynthID is a separate, unofficial research project. It is not Google's detector, and its results can be wrong. The project also offers watermark removal, which TraceWipe does not include or use. Cleaning never scores images. If the scorer fails, or its answer is not a true or false decision or a score from 0 to 1, SynthID is reported as not checked.
