# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/). The text, JSON fields and exit codes of the commands can change in a minor version. Such changes are listed at the top of its entry.

## [1.2.0] - 2026-12-30

**If you use TraceWipe in scripts:** exit codes and JSON output changed in this version.

- `tracewipe-scan` exits with code 1 when it lists a skipped file, and with code 2 for damaged files and folders it cannot open.
- `tracewipe-detect` exits with code 2 when a check failed or covered only part of an image.
- `tracewipe-detect --json` gives a list for several inputs, no longer has the `lsb` and `lsb_note` fields, and sets `has_ai_metadata` only when a record names AI.

**Clean these originals again:** Office files, PDF files with review notes or deleted pages, images from Stable Diffusion tools, SVG drawings with animated WebP images, transparent GIF images with many colors, grayscale images with a color profile, multi-page TIFF files and text files that are not in UTF-8. The entries under Fixed say why.

### Added

- All four commands share one terminal design: a header, the current file or a progress bar, aligned results with a symbol and a word, and a summary. Output sent to a file or another program stays plain text.
- `tracewipe-scan` counts the supported files before it starts. With `--clean` it shows how many items it removed from each file and where the copies are.
- `-o` as a short form of `--output-dir` in `tracewipe-web`.
- `tracewipe-scan` warns when `--format` or `--quality` is used without `--clean`.
- The Stable Diffusion watermark check also covers later frames of animations and later pages of TIFF files, up to a limit. Frames over the limit are reported as not checked.
- `tracewipe-detect` lists checks that failed or were incomplete, and finds EXIF data on later pages of TIFF files.
- A 32 MB limit on requests to the web interface other than uploads.
- The optional watermark check also recognizes the marks of Stable Diffusion 2 and FLUX.
- `tracewipe-scan --clean` lists each item it removed, and the notes about a copy, such as reduced color depth or a removed signature.
- `tracewipe-scan` lists photos and videos in formats it cannot read, such as HEIC, and every skipped file that was named directly.
- C2PA records attached to PDF files are reported. They stay in the copy.
- `tracewipe-detect --json` has an `unchecked` list with the checks that failed or were incomplete.
- PDF files: text in custom entries with a prefixed name, such as `/ACME_Author`, is reported in nested objects too, and JPEG images stored inside page code are reported as not checked.
- Office files: links to other Excel workbooks and to other linked files, such as a workbook on SharePoint or OneDrive behind a chart, are reported, because the values copied from them stay in the file.
- Word files: the full path of the file is reported when a field shows it, for example in a footer. The text stays in the copy.
- Excel files: the source rows stored for pivot tables, and file paths in formulas and charts, are reported.
- Office and PDF files: links that open another file are reported in more forms, such as relative paths and network paths.
- SVG drawings: the source diagram that draw.io stores in a drawing is reported.
- `tracewipe-scan` states that it cannot check pixel watermarks such as SynthID when the files include images.
- When several files are added to the web interface at once, it counts the results and opens the one that needs the most attention. Results that are not clean say what to do next.
- The web interface, the help texts and the guide say that cleaning also removes author, copyright, C2PA and AI provenance information.

### Changed

- Text files keep their encoding. Files in an unknown encoding are copied without changes and are **Partly checked**.
- An image that loses pages or frames, such as a multi-page TIFF file, is **Partly checked** instead of **Clean**.
- The web interface shows the notes about a copy next to the result.
- The output folder in the web interface is also applied when you leave the field.
- Errors from all commands are one line that starts with `error:`, without the usage text.
- `tracewipe-scan` keeps the results so far when it is stopped with Ctrl+C. All commands stop without a Python error and exit with code 130.
- `tracewipe-detect` exits with code 2 when a check failed or covered only part of an image, also when AI or provenance marks were found.
- `tracewipe-scan` reports an image with too many pixels as an error with exit code 2. Very large ones were skipped with exit code 0.
- `tracewipe-detect` exits with code 2 when SynthID scoring was requested but failed or gave a malformed answer. Before, it could exit with code 0 and say that no marks were found.
- `tracewipe-web` exits with code 2 instead of 1 when it cannot start.
- Cleaned Office files get the extension that matches their content. Before, they kept the extension of the original name, even if it was wrong.
- Results in the web interface start with the word for their status, such as **Clean** or **Residual data**. The guide states what a **Clean** result does not cover.
- Text in the web interface is at least 14 pixels in size and has more contrast. The component labels show their state in words, and the header no longer overlaps in narrow windows.
- In the web interface, the **Light or dark** button stays in the upper-right corner, the blocks line up, and the input panel fills narrow windows. The start page says that cleaning starts when a file is added.
- Grayscale images with 32 bits per pixel are refused with an explanation, because their values cannot be kept.
- HTML files are **Partly checked** instead of **Clean**, because their author details, comments, scripts and embedded images are not inspected.
- RTF files are refused. The web interface treated them as plain text and kept the author details in them. If you cleaned RTF files, check the copies.
- The note about 16-bit images also covers color images, which are reduced to 8 bits per channel.
- Office files: saved printer settings, which can hold printer, server and user names, are removed. Before, they were kept and reported.
- Rich is now a direct dependency. It was already installed with Gradio.

### Fixed

- Word files with a cover page or other fields that show document properties lost the visible title, subtitle, author or company without a note. This text now stays on the page, including a name shown there. If you cleaned such files, clean the originals again.
- Files added to the web interface while others were being cleaned were ignored without a message. The upload area now accepts new files again when the current ones are done.
- After more than 200 files at once, the web interface counted only the last 200, so a failed file could go unnoticed.
- A watermark in the pixels could be listed as removed. The result now says when it can no longer be read in the copy.
- Excel could not open cleaned workbooks with notes by several people, or with more than one comment thread, without repairing them, and comment threads became plain notes. If you cleaned such files, clean the originals again.
- Photos with a rotation tag, such as portrait phone photos, were turned sideways and stretched in cleaned Office files. If you cleaned such files, clean the originals again.
- Transparent GIF images could lose colors without a note.
- Grayscale images with a gray color profile became slightly too dark or too light. The profile is now applied.
- On Windows, commands could hang when the output folder did not allow writing. They now stop with an error.
- `tracewipe-scan --clean` cleaned nothing and exited with code 0 when the scanned folder was the output folder or inside it. This is now an error with exit code 2.
- PDF files: file paths in text with line breaks were not reported, and a path that stays in the copy could also be listed as removed.
- PowerPoint files kept a list of editing times without reporting it. It is now removed.
- An error message in the web interface could show text from a damaged PDF file as part of the page, with links and pictures from other websites. Loading such a picture tells its website that the file was opened. Messages now show plain text only.
- Text files in encodings other than UTF-8 and UTF-16, such as Russian or Japanese text, and UTF-16 files without a byte order mark became unreadable, and XML files in UTF-16 could not be opened, while the result was **Clean**. If you cleaned such files, go back to the originals.
- Multi-page TIFF files were saved with their first page only, and the result was **Clean**. If you cleaned such files, go back to the originals.
- Data stayed in some cleaned files without being reported: revision IDs in Word styles, names in the review status notes of PDF files, deleted PDF pages that something in the file still pointed to, and prompts that Stable Diffusion tools hide in the lowest bits of the pixels. They are now removed.
- Excel files with notes were always **Partly checked**, because the drawings behind the notes were not inspected. They are now inspected. File paths in them are removed or reported.
- Office files: an old list of links in the document properties, which can hold file paths, stayed without being reported. It is now removed.
- Hidden text inside a made-up flag emoji stayed in cleaned text, and the result was **Clean**. Only the flags of England, Scotland and Wales keep their hidden characters.
- A caption, title or keyword that only mentions an AI company or product, and names that contain one, such as "Lumapix", are no longer reported as AI marks.
- PNG and WebP images with a C2PA record that names AI showed "AI metadata: no", and the IPTC source type `compositeSynthetic` was not recognized.
- `tracewipe-scan` reported unsupported files over 100 MB, such as videos, as errors. They are now skipped like smaller ones.
- When only the first page or frame of an image is in the copy, the web interface says so in the result and the queue.
- Text files with very many hidden characters used a lot of memory in the web interface.
- The hint in the empty text box had too little contrast, and the selected image output was hard to see in light mode and in high contrast mode.
- A file chosen as the output folder in the web interface gave a misleading error.
- `tracewipe-scan` did not mention folders it could not open or damaged images, and exited with code 0.
- Damaged images were called an unsupported file type.
- Photos with a C2PA record from a camera were reported as having AI metadata.
- AI prompts that ComfyUI stores in WebP files were not reported as an AI mark.
- `tracewipe-detect --json` was not valid JSON when a photo held an unknown lens value.
- In narrow or zoomed windows, the web interface shows the result as soon as it is ready. Before, it appeared below the visible part of the page.
- An error in pasted text left the previous result on the page.
- Screen readers were not told the result when the same file was cleaned twice.
- The WebP choice was cut off on small screens.
- The web interface no longer saves a history of its runs in your browser. Earlier versions kept pasted text, file names, file paths and results there, including details that had been removed from a file, and they stayed after the server stopped. This version deletes those records the first time you open the web interface in the same browser, at the same address and port. If you used another browser, address or port, open the web interface there as well, or clear the browser's site data for that address.
- 16-bit grayscale images with a color profile, or saved as JPEG or WebP, became almost completely white. They are now scaled to 8 bits, and the result notes this. If you cleaned such images, check the copies.
- Names stayed in some cleaned files without being reported: in PowerPoint's co-authoring history, at the start of Excel notes and in the visible stamp of a PDF signature. They are now removed. A name elsewhere in the text of an Excel note is reported. If you cleaned such files, clean the originals again.
- GPS positions, creator, copyright, owner and serial numbers that an image holds only in XMP were not listed. They were already removed from cleaned copies.
- Many Word files were marked **Residual data** because of harmless values, such as the name of the default template `Normal`, a language or a number. Only values that can identify someone, such as names, companies and titles, are now searched for in the cleaned copy.
- Cleaned Office files kept a list of titles in their properties, which can hold an old document title or the names of sheets. It is now removed. If you cleaned Office files, clean the originals again.
- PDF files that need a password were called damaged, and files that only restrict printing or copying were called password-protected. Both are still refused, now with the right reason.
- An empty list of sources, which Word stores in many files, is no longer reported as custom data.
- PDF files: author and program details attached to a section or picture inside the document are removed. Before, they were reported but kept.
- Some damaged GIF files gave an unexpected error. They are now named as damaged.
- Standard color settings of PDF files are no longer reported as custom data.
- `tracewipe-detect` could say that no identifying metadata was found when an image held an XMP description, title or other XMP data, PNG text with a name it did not know, other EXIF text, such as a title or document name, or GPS data without a readable position.
- Text cleaning changed text that was not hidden or disguised: the Greek letter nu in formulas, Cyrillic endings on Latin abbreviations, visible Arabic and Syriac signs, and joiners at the end of words in Indic scripts. If you cleaned such text, compare the copy with the original.
- On Linux and macOS, cleaned files could not be saved to drives without hard links, such as camera cards.
- The upload area, the quality slider, the text fields and the **Light or dark** button show when they have the keyboard focus.
- In high contrast mode, the handle of the quality slider was not visible.
- The IPTC source type `digitalCapture`, which stands for a camera photo, is no longer reported as an AI mark. "Made with Google AI" and the IPTC fields for AI systems and prompts are recognized.
- The Stable Diffusion watermark check missed marks that were slightly damaged. A mark that matches at least 85%, or 75% for the longer mark of the original Stable Diffusion, is now reported as likely.
- The structure of an image was listed twice among the findings.
- The web interface refuses more kinds of requests from other websites.
- The choices for the image output and the queue can be reached with the keyboard, and screen readers are told each result.
- Extra data inside the frames of an animated WebP image was not detected. When such an image was embedded in an SVG drawing, the data stayed in the cleaned copy and the result was **Clean**. If you cleaned SVG drawings with animated WebP images in them, clean the originals again.
- Images embedded in SVG drawings are reported as not checked when their structure is damaged or their type cannot be checked, such as AVIF. Before, they were not mentioned.
- Ordinary names and words, such as "Gemini Rossi", "Claude Monet" or "Magnetic flux", are no longer reported as AI marks, and other data in a JPEG APP11 segment is no longer reported as a C2PA manifest.
- A C2PA manifest is reported only when a complete C2PA record is in the place the image format uses for it, or when c2patool finds one. Text that mentions C2PA, damaged records and stray bytes that look like a record no longer count.
- PNG text named `prompt`, `workflow`, `parameters`, `dream`, `generation_data` or `comfy` counts as an AI mark only when it holds generator settings. A prompt without settings is still reported as metadata and removed.
- "DALL·E" with its usual dot is recognized as an AI generator.
- `tracewipe-scan` counted a PNG image with too much compressed text, or a color profile that is too large, as unsupported without naming it. It is now listed as an error, with exit code 2.
- Images over the pixel limit no longer print a Python warning in addition to the error.
- `tracewipe-clean` lists an output structure that it could not verify under "Not checked" instead of "Still present".
- The web interface no longer shows the watermarks-remover step as done when it failed.
- A c2patool run without a usable answer is reported as not checked.
- The SynthID result no longer contradicts itself when the scorer's score and its answer differ, and malformed answers no longer count as a detection or stop the report with an error.
- A chunked upload that also states a size can no longer get around the storage limit of the web interface.
- `tracewipe-detect` said that no AI or provenance marks were found, with exit code 0, when watermarks-remover could not be loaded. It now says that this was not fully checked and exits with code 2.
- `tracewipe-detect` explains what to check when SynthID scoring does not work, instead of showing a Python error.
- `tracewipe-detect --json` includes files that do not exist, with an `error` field. Before, they were left out. With several inputs, the output is now always a list.
- `tracewipe-web` shows a clear error when the port is out of range or in use, when the address does not belong to this computer, or when the output folder is a file.

- Most invisible Unicode characters stayed in cleaned text without being reported, and the result was **Clean**. Every character that Unicode defines as invisible by default is now removed, apart from those that TraceWipe keeps for emoji and for the spelling of some scripts. If you cleaned text, clean the original again.
- Zero-width joiners stayed between letters of scripts that do not use them, such as Chinese, Japanese, Korean, Hebrew and Thai, and the result was **Clean**. They are now removed.
- Data hidden in variation selectors after emoji and Chinese characters stayed in cleaned text, and the result was **Clean**. After emoji and symbols, only the selectors that choose their text or emoji style, or a variant of an operator, are kept. After Chinese characters they are kept and the text is **Partly checked**, because Japanese names use them too.
- PDF files made by saving web pages kept the addresses and times of the captured pages, although web capture information was listed as removed. If you cleaned such files, clean the originals again.
- PDF files: JPEG images that use the short filter name `/DCT` kept their metadata, and the result was **Clean**. The metadata is now removed.
- PDF files: images in formats TraceWipe cannot read, such as JBIG2 in scanned documents, were not mentioned. Such files are now **Partly checked**.
- SVG drawings: images embedded with an unusual address, such as one with the file name `photo(1).png` in it, kept their metadata, and the result was **Clean**. The metadata is now removed. An address TraceWipe cannot read is reported as not checked.
- Small crafted SVG, Excel, Word and TIFF files could keep TraceWipe busy for the full five minutes per file. They are now cleaned faster or refused. TIFF images with more than 2,000 pages are refused, and images in an Office document over 2,000,000,000 pixels in total are reported as not checked.
- A small crafted file with a very large number of findings could use up the memory and end a scan or the web interface, and the results of the other files were lost. A report now lists up to 1,000 lines of each kind for one file, and then says how many more there are.
- The web interface now asks for its password on the default address `127.0.0.1` too. Before, another account on the same computer could use it, change the output folder and save files with your rights.
- Cleaning text removed the Mongolian vowel separator, the joiner directly after the common Persian and Arabic letters at the end of a word, as in the abbreviation `ه‍.ش`, and the one between a Persian or Arabic digit and a letter, as in `۵‌ام`. They are now kept.

### Removed

- The LSB steganography check in `tracewipe-detect`, with the `lsb` and `lsb_note` fields in its JSON output. It rarely found hidden data and also reacted to noisy photos.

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

[1.2.0]: https://github.com/redcrewai/tracewipe/releases/tag/v1.2.0
[1.1.1]: https://github.com/redcrewai/tracewipe/releases/tag/v1.1.1
[1.1.0]: https://github.com/redcrewai/tracewipe/releases/tag/v1.1.0
