# Supported files

TraceWipe accepts images, SVG drawings, PDF documents, Microsoft Office files and plain text. This page lists what it removes from each type, what it keeps on purpose and what it reports as not checked.

Cleaning also removes author, copyright, C2PA and AI provenance information. The exceptions are C2PA records in PDF and Office files, which are kept and reported. Keep the original if you need it, and read [Responsible use](responsible-use.md).

## Images

JPEG, PNG, WebP, GIF, TIFF and BMP. MPO files are saved as JPEG. Other formats, such as EPS and WMF, are refused, whatever the file is named.

**Removed:** EXIF (camera, serial numbers, GPS, timestamps, software), XMP, IPTC, ICC profiles (after converting the pixels to sRGB), PNG text chunks such as Stable Diffusion and ComfyUI prompts, JPEG comments, Photoshop blocks, embedded thumbnails, data appended after the image, and C2PA and JUMBF manifests. Colors hidden under fully transparent pixels, which can reveal erased content, are cleared. A prompt that Stable Diffusion tools hide in the lowest bits of the pixels (`stealth_pnginfo` and its variants) is cleared too, which changes pixel values by at most 1. JPEG output is written with standard quantization tables, which replaces the original encoder's fingerprint.

**Kept:** the picture. PNG, GIF, BMP and TIFF output is lossless, apart from the color conversion. JPEG and WebP images are compressed again, which changes pixel values slightly. Transparent areas become white in JPEG output. 16-bit grayscale stays 16-bit in PNG and TIFF output. With a color profile or in other formats it is reduced to 8 bits. Color images with 16 bits per channel are always reduced to 8 bits. The result notes both. Grayscale images with 32 bits per pixel are refused, because their values cannot be kept. A GIF frame can hold 256 colors. If a frame needs more, its colors are reduced, and the result notes this. Animated GIF and WebP files keep all frames, frame durations and the loop count. Other formats, such as multi-page TIFF files, keep the first page or frame only. The result is then **Partly checked** and says how many there were, so keep the original. MPO photos keep the main picture, and the result notes this.

[How it works](how-it-works.md#cleaning-an-image) describes each step.

## PDF

`.pdf` files without a password or restrictions, such as a ban on printing or copying.

**Removed:**

- The document information dictionary, which holds the author, creator, producer and dates.
- XMP metadata streams and metadata references on pages, images and forms.
- The file identifier (`/ID`), `/PieceInfo` application data and `/LastModified` timestamps.
- Annotation authors, which become "Author", and the IDs, creation dates and modification dates of every annotation.
- The text of review status notes, such as "Accepted set by" and a name, which becomes the status alone.
- Deleted pages that are still stored in the file.
- Page thumbnails, web capture information, and the creator and user names of each layer.
- Comments in the code of a page, up to the first picture stored inside that code.
- Application segments, comments and appended data in embedded JPEG images, including JPEGs wrapped in other filters such as `/ASCII85Decode` or `/FlateDecode`. The images are not re-encoded.
- Every object that can no longer be reached from the document catalog.
- Digital signatures, with the signer's name and certificates. Cleaning would make a signature invalid, so the cleaned copy is not signed. The visible stamp of the signature field is removed too.

**Kept:** page content, comment text, form field names, fonts and attachments.

**Kept and reported:** C2PA records, paths to files on a computer or file server, for example in links, links that open another file, custom entries on the document or a page, text in entries elsewhere whose name starts with a prefix, such as `/ACME_Author`, text in color profile entries other than common profile names, and page code comments that may be part of picture or text data.

**Not checked:** other custom entries inside other objects.

**Reported as not checked:** JavaScript, page code that cannot be decoded, XFA form data, attachments, including annotation and associated-file attachments, JPEG 2000 images, JPEG images stored inside page code, and images in formats TraceWipe cannot read, such as JBIG2 in scanned documents.

## Office documents

`.docx`, `.xlsx` and `.pptx`, including their macro-enabled and template variants. The cleaned copy gets the extension that matches its content, so a Word document named `report.xlsx` is saved as `.docx`.

**Removed:**

- Core, application and custom document properties, such as author, last modified by, company, manager, template, editing time and the list of sheet, slide and section titles, and any application property that is not a standard statistic.
- Word revision session IDs (`rsid`), also in styles, and revision and comment dates.
- Comment and tracked-change authors and initials, which become "Author" and "A", and account IDs. Several authors of Excel notes become "Author", "Author 2" and so on.
- Excel and PowerPoint comment authors and account IDs, and the author name that Excel puts at the start of a note.
- PowerPoint's co-authoring history, which lists who changed what and when, and its list of editing times.
- Excel shared-workbook revision user names, with their timestamps reset to a fixed value.
- Metadata segments, comments and appended data in embedded JPEGs, without re-encoding or turning them.
- Metadata in every other embedded PNG, GIF, WebP, TIFF and BMP image, which is rebuilt from its pixels.
- Saved printer settings, which can hold printer, server and user names. The page setup, such as the orientation, stays.
- The folder path that Excel stores in a workbook, and the link from a Word document to its template, which often holds a user name.
- The preview thumbnail, a small picture of the document.
- The name and date of the last refresh of Excel pivot tables.
- Word document variables and mail merge settings, with the data source, query and recipient list. Fields that show a document variable no longer update.
- The persistent document IDs of Word and Excel files.
- User names in Excel custom views and scenarios, and in Word editing permissions. Custom views become "View 1", "View 2" and so on.
- Comments on Excel defined names, and nonstandard values in write protection settings.
- XML comments and processing instructions, which Office does not show.
- Local file paths in picture names and descriptions. Other alt text is kept.
- ZIP entry timestamps and the archive comment.
- Digital signatures. Cleaning would make a signature invalid, so the cleaned copy is not signed.

**Kept:** document text, comments, tracked changes and paragraph IDs (`w14:paraId`). Document text includes the title, author or company shown on a Word cover page, which no longer changes with the document properties. This includes hidden sheets, rows and slides, speaker notes and hidden text, which are not listed in the result.

**Kept and reported:** sensitivity labels such as Confidential, Excel and PowerPoint comment dates, custom XML data parts, including any names inside them, links and other paths to files on a computer or file server, including the file's own path when a Word field shows it, for example in a footer, PowerPoint tags stored by add-ins, content control names, parts that nothing in the document links to, elements and attributes from unknown namespaces, links to other Excel workbooks and other linked files, also on websites such as SharePoint, whose copied values stay in the file, other links that are not web addresses, the source rows that Excel stores for pivot tables, which can stay after the sheet they came from is deleted, and Excel data connections. Removing links and connections could break formulas, pictures and data refresh. Remove them in Office if you do not want to share them.

**Not checked:** unknown attributes without a namespace in Excel and PowerPoint parts, and settings that Office add-ins store in the file.

**Reported as not checked:** embedded images in other formats such as EMF, WMF and SVG, embedded objects and macro projects.

## SVG

SVG drawings, recognized by their content, not their file name. The cleaned file stays an SVG and is saved as UTF-8. A file that is not valid XML, for example because it uses an undeclared namespace prefix, fails with a message and nothing is saved. An HTML or Markdown page that contains an SVG is treated as text. SVG cleaning needs watermarks-remover, which is bundled. If it cannot be loaded, SVG files fail with a message saying so.

**Removed:**

- `<metadata>` elements, and RDF, Dublin Core, Creative Commons, C2PA and XMP elements and attributes anywhere in the file.
- The `DOCTYPE`, after the entities it declares are replaced with their values. External entities are never loaded.
- Comments that mention a generator, C2PA, provenance or an AI tool.
- The `generator`, `inkscape:version` and `sodipodi:docname` attributes on the root `<svg>` element.
- Processing instructions, except links to style sheets.
- Comments inside `<style>` elements.
- Metadata in PNG, JPEG, WebP, GIF, TIFF, BMP, AVIF and HEIC images embedded as `data:` URIs.

**Kept:** the drawing, titles, descriptions, element IDs and links to external files. The linked files are not checked. Links and styles inside the drawing depend on the element IDs. Drawing programs often create them from layer names, so check them for names you do not want to share.

**Kept and reported:** paths to files on a computer or file server, the source diagram that draw.io stores in the drawing, other comments, `data-` attributes, and editor data such as Inkscape's `sodipodi:namedview` and `inkscape:export-filename`, which can contain a file path. Elements and attributes from any other namespace, such as Adobe Illustrator's, count as editor data. These are listed as still present, so a drawing that contains them is marked **Residual data**.

**Not checked:** comments inside `style` attributes and scripts.

**Reported as not checked:** SVG, AVIF and HEIC images embedded in the drawing as `data:` URIs, embedded images with a damaged structure, and image addresses that cannot be read.

## Text

Text pasted into the interface, or `.txt`, `.md`, `.csv`, `.json`, `.html` and other plain-text files. Files in UTF-8, or in UTF-16 with a byte order mark, are cleaned and keep their encoding. Files in other encodings, such as Windows-1252 or Shift JIS, and UTF-16 files without a byte order mark are copied without changes and reported as not checked. Save them as UTF-8 first.

**Removed or replaced:**

- Zero-width characters, bidirectional controls, soft hyphens, tag characters, Hangul fillers and other invisible format and control characters are removed.
- Unusual spaces become ordinary spaces.
- Line and paragraph separators become line breaks.
- Cyrillic and Greek look-alike letters inside Latin words become their Latin equivalents, for example `paypal` written with a Cyrillic a (U+0430) in place of the first Latin a.

**Kept:** real uses of these characters. That includes emoji sequences built with zero-width joiners and variation selectors, subdivision flags, joiners that scripts such as Arabic, Persian and Indic scripts use, for example in the abbreviation `ه‍.ش`, the Mongolian vowel separator, and words written entirely in Cyrillic or Greek. A word that also has other Cyrillic or Greek letters, such as `SMSка`, is not changed, and neither is the Greek letter ν (nu), which formulas use.

**Reported as not checked:** the metadata, comments, scripts and embedded images of HTML files, text in an unknown encoding, and variation selectors after Chinese characters, which stay in the copy. They choose the form of a character, for example in Japanese names, but can also hide data.

## Not supported

Legacy Office formats (`.doc`, `.xls`, `.ppt`), RTF files, encrypted or rights-protected Office and PDF files, and audio and video files.

## Limits

| Limit | Value |
| --- | --- |
| Upload size | 100 MB per file |
| Text length | 2,000,000 characters |
| Image size | 100,000,000 pixels per frame |
| Animation | 1,000 frames and 400,000,000 decoded pixels in total |
| TIFF pages | 2,000 |
| Images in one Office document | 2,000,000,000 decoded pixels in total. Images over the limit are reported as not checked. |
| SVG comments and processing instructions outside the drawing | 10,000 |
| Stable Diffusion watermark check | The first frame and up to 100,000,000 pixels in later frames, counting at least 65,536 for each frame. The rest is reported as not checked. |
| Office archives | 10,000 entries and 512 MB uncompressed |
| Office XML parts | 10,000,000 elements and attributes per part |
| PDF streams | 512 MB in total after decompression |
| SVG nesting | 1,000 levels of nested elements |
