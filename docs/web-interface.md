# The web interface

## Starting it

```bash
tracewipe-web
```

The interface opens in your browser at <http://127.0.0.1:8765/>. Sign in with the user name `tracewipe` and the password shown in the terminal, which is new each time the server starts. The terminal also shows the address and the output folder. Stop it with Ctrl+C. If the port is already in use, choose another one with `--port`.

| Option | Default | What it does |
| --- | --- | --- |
| `--host ADDR` | `127.0.0.1` | Sets the address to listen on. The default accepts connections from this computer only. The connection is not encrypted, so use another address only on a network you trust. |
| `--port N` | `8765` | Sets the port to listen on, from 1 to 65535. |
| `-o`, `--output-dir FOLDER` | `output` in the folder you start it from | Sets the folder where cleaned files are saved when the server starts. You can change it later in the interface. See [Choosing the output folder](#choosing-the-output-folder). |
| `--repo PATH` | bundled copy | Uses another watermarks-remover installation. See [How it works](how-it-works.md#watermarks-remover). |
| `--no-browser` | off | Does not open a browser window on start. |

## Optional components

The labels under the title show each component and its state. **ready** means it is in use. **not installed** means an optional component is missing. TraceWipe works without it, and [Getting started](getting-started.md#optional-components) explains how to add it. **not loaded** on **watermarks-remover** means the bundled copy could not be loaded, so the C2PA and AI provenance checks are off.

## Adding files and text

The input panel is on the left, and the result of the selected item is on the right.

- **Files** tab: drop one or more files onto the upload area, or select it to browse. Cleaning starts as soon as the upload finishes, so choose the settings first.
- **Paste an image (Ctrl+V)**: open this section under the upload area and paste an image from the clipboard. It is cleaned straight away. Clipboard images contain pixels only, so upload the original file if you want to check its metadata.
- **Paste text** tab: paste or type text, then select **Clean text**.

For images, **Image output** keeps the input format (**Same**) or converts to PNG, JPEG or WebP. PNG is lossless. JPEG and WebP images are compressed again, also with **Same**. **Quality**, from 40 to 100, sets the compression for JPEG and WebP and is hidden when PNG is selected. These settings apply to files added after you change them.

All controls work with the keyboard. Use Tab to move between the choices of **Image output** and the entries of the **Queue**, and Space to select one. The exception is the handle of the before and after view, which needs a mouse or touch. Screen readers are told the result when a file is done.

The interface opens in dark mode. The **Light or dark** button in the upper-right corner switches between the two modes. To open it in light mode, add `?__theme=light` to the address, for example `http://127.0.0.1:8765/?__theme=light`.

## Choosing the output folder

The **Output folder** field in the input panel shows where cleaned files are saved. It starts with the `output` folder inside the folder you started TraceWipe from, or the folder given with `--output-dir`.

To save somewhere else, type or paste a folder path into the field and press Enter or leave the field, or select **Browse…** to choose a folder in a dialog on your computer. A folder that does not exist yet is created. If the path cannot be used, for example because it points to a file or you cannot write to it, a message explains why and the previous folder stays in use.

The new folder applies to files added after the change, in every browser tab that has the interface open. It lasts until the server stops. The next start uses `--output-dir` or the default again.

The folder can be changed only when the interface listens on this computer, which is the default. When you start it with another `--host` address, the field is read-only and the folder stays as set by `--output-dir`, so people on the network cannot make TraceWipe write to other folders. **Browse…** is hidden when Python's Tk support is not installed. Type the path instead.

## The queue

Files are cleaned one at a time. While files are being cleaned, the upload area accepts no new ones. Add more when it is empty again. Each result is added to the **Queue** under the input panel, starting with its status. When you add several files at once, the page shows a line that counts the results and opens the one that needs the most attention. Select an entry to show its result again, or select **Clear** to empty the queue.

| Status | Marker | What it means |
| --- | --- | --- |
| Clean | ✅ | Nothing detectable was found in the copy, and every installed check ran. Optional checks that are not installed and the parts listed as "Not checked" in [Supported files](supported-files.md) are not covered. |
| Partly checked | ❔ | Nothing detectable remains in the parts that were inspected, but some content could not be inspected, for example an embedded image in an unsupported format, or a check failed, covered only part of an animation, or could not run because watermarks-remover did not load. Also shown when only the first page or frame of an image is in the copy. |
| Residual data | ⚠ | Some items can still be detected in the cleaned file. |
| Failed | ❌ | The file could not be processed. The reason is shown. |

## Reading a result

| Section | What it shows |
| --- | --- |
| Summary | The verdict, the file size before and after, how long it took, where the file was saved, any notes and the limitations for this file type. |
| Cleaned file | A download link for the cleaned file. |
| Before ⟷ After | For images, a slider that compares the original and the cleaned image. For text, the original with each hidden or replaced character marked, for example `⟨ZWSP⟩`, next to the cleaned text. In a text with thousands of such characters, only the first part of the original is shown. |
| Findings | Every item found in the original, marked as removed or still present, and every part that could not be inspected. |
| Technical details | A property-by-property comparison, including hashes, metadata counts, the ICC profile and the JPEG encoder fingerprint. Below the table are the cleaning steps that ran, the steps that did not run, and any notes. |

The findings come from inspecting the saved file again, not from the cleaning step's own log.

## Saved files

TraceWipe writes to the output folder only, and does not know which folder an uploaded file came from. If you also select the file under **Cleaned file**, your browser saves another copy in its own download location.

Cleaned files are saved as `<name>.clean.<ext>` in the output folder. If that name is taken, a number is added, as in `<name>.clean-1.<ext>` and `<name>.clean-2.<ext>`. Existing files are never overwritten, and a file appears in the output folder only once it is complete. On Linux and macOS, drives without hard links, such as most camera cards, can show an empty file for a moment first.

## Temporary files

Uploads, previews and download copies are kept in a working folder inside your system's temporary folder. Files older than one hour are deleted, and the whole folder is deleted when you stop the server with Ctrl+C.

If the server ends in another way, for example when its window is closed or the computer loses power, the folder stays on disk, including the original files you uploaded. TraceWipe deletes it the next time the web interface starts, unless the server that left it was started less than a minute before.

TraceWipe keeps the working folder to about 2 GB. When it is full, the previews and download copies of the oldest results are deleted first. If that does not free enough space, new uploads and cleaning are refused until older files are deleted or the server is restarted. The folder can go over the limit by the size of the results of the file being cleaned. Up to 20 requests can wait to be processed. The output folder has no size limit. Requests other than uploads can be up to 32 MB.

The web interface does not save a history of its runs in your browser. Version 1.1.1 and earlier did. Opening the interface deletes the records those versions left in the same browser, at the same address and port.

Results whose previews were deleted stay in the **Queue**, and their cleaned files stay in the output folder.

## HTTP API

The interface also serves an HTTP API on the same address. You can call it with the `gradio_client` package.
