# Limitations

TraceWipe removes information stored around the content of a file and checks the result. It does not change what the file shows, and some kinds of hidden marks are out of its reach.

**Watermarks inside an image's pixels are not removed.** SynthID, Digimarc, StegaStamp, Tree-Ring and similar marks are part of the pixel values. TraceWipe cannot remove them, and no local check can prove that they are absent. A clean result means that the checks that ran found nothing. Optional checks that are not installed are not part of it.

**The Stable Diffusion watermark check misses many marks.** The optional decoder often cannot read a mark even in an unchanged image. Saving the image as JPEG, resizing it or cropping it usually makes the mark unreadable. It covers the marks that the original Stable Diffusion, SDXL and FLUX software adds, and other programs often add none. A result that says **decoded** matched the whole mark. **Likely** means that at least 85% of its bits matched, or 75% for the longer mark of the original Stable Diffusion. Finding none does not show that an image is unmarked.

**C2PA records are found, not verified.** TraceWipe reports that a file holds a C2PA record. It does not check the signature or whether the record is true.

**C2PA records in PDF and Office files are kept.** They are reported, and the result is **Residual data**.

**The perceptual hash does not change.** Perceptual hashes are designed to match visually similar copies, so the cleaned image still matches the original.

**Hidden parts of Office files are kept.** Hidden sheets, rows and slides, speaker notes and hidden text are content, so TraceWipe keeps them and does not list them. The parts of a picture that were cropped away also stay. Look for them in Office before you share the file, for example with **Inspect Document**.

**HTML files are only partly checked.** TraceWipe checks their characters, but not author details, comments, scripts or embedded images.

**Text cleaning works on characters.** It does not find statistical watermarks hidden in word choice, which some AI text generators add.

**Rotated PNG and TIFF pictures in Office files can change.** If such a picture has a rotation tag, the cleaned copy can show it sideways and stretched, without a note. Compare the pages with the original. JPEG photos are not affected.

**Color profiles inside documents are kept.** TraceWipe keeps the color profiles of PDF files, and valid ICC profiles in JPEGs embedded in PDF and Office files, so that colors stay correct, and it does not report them. A profile's description and copyright text can point to the software or device that made it, and a profile made for one monitor or scanner can hold its serial number or a person's name.

**Data stored by Office add-ins is kept.** An add-in can save its own settings in a document, for example the account name of the person who used it. TraceWipe keeps these settings and does not report them.

**A clean file is not an anonymous file.** Faces, names, signatures, landmarks, document text and the file name can still identify a person or a place.

**Signed files lose their signatures.** Cleaning changes the file, which would make a digital signature invalid, so TraceWipe removes signatures from PDF and Office files. Sign the cleaned copy again if you need a signed version.

**Sensitivity labels are kept.** A Microsoft sensitivity label marks a document as Confidential or similar and names the organization that set it. Removing it can go against your organization's rules, so TraceWipe keeps it and the result is **Residual data**.

**Office files are checked as packages, not in Office.** TraceWipe cleans and checks the ZIP package and its XML parts. It does not open the result in Microsoft Office.

**Some file types are not supported.** Legacy Office formats, encrypted or rights-protected files, and audio and video files are rejected. Encrypted files are never decrypted. [Supported files](supported-files.md) lists the parts of supported files that are kept or not checked.
