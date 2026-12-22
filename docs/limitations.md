# Limitations

TraceWipe removes information stored around the content of a file and checks the result. It does not change what the file shows, and some kinds of hidden marks are out of its reach.

**Watermarks inside an image's pixels are not removed.** SynthID, Digimarc, StegaStamp, Tree-Ring and similar marks are part of the pixel values. TraceWipe cannot remove them, and no local check can prove that they are absent. A clean result means that the checks that ran found nothing. Optional checks that are not installed are not part of it.

**The Stable Diffusion watermark check misses many marks.** The optional decoder often cannot read a mark even in an unchanged image. Saving the image as JPEG, resizing it or cropping it usually makes the mark unreadable. Finding a mark is meaningful. Finding none does not show that an image is unmarked.

**C2PA records are found, not verified.** TraceWipe reports that a file holds a C2PA record. It does not check the signature or whether the record is true.

**The perceptual hash does not change.** Perceptual hashes are designed to match visually similar copies, so the cleaned image still matches the original.

**The LSB steganography check is a rough guide.** It is a statistical test, and noisy or grainy photos can trigger it.

**Text cleaning works on characters.** It does not find statistical watermarks hidden in word choice, which some AI text generators add.

**Valid ICC profiles in embedded JPEGs are kept.** In PDF and Office files, TraceWipe keeps valid color profiles in embedded JPEGs so that colors stay correct, and it does not report them. A profile's description and copyright text can point to the software or device that made it.

**A clean file is not an anonymous file.** Faces, names, signatures, landmarks, document text and the file name can still identify a person or a place.

**Signed files lose their signatures.** Cleaning changes the file, which would make a digital signature invalid, so TraceWipe removes signatures from PDF and Office files. Sign the cleaned copy again if you need a signed version.

**Sensitivity labels are kept.** A Microsoft sensitivity label marks a document as Confidential or similar and names the organization that set it. Removing it can go against your organization's rules, so TraceWipe keeps it and the result is **Residual data**.

**Office files are checked as packages, not in Office.** TraceWipe cleans and checks the ZIP package and its XML parts. It does not open the result in Microsoft Office.

**Some file types are not supported.** Legacy Office formats, encrypted or rights-protected files, and audio and video files are rejected. Encrypted files are never decrypted. [Supported files](supported-files.md) lists the parts of supported files that are kept or not checked.
