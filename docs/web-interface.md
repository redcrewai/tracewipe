# The web interface

## Starting it

```bash
tracewipe-web
```

The interface opens in your browser at <http://127.0.0.1:8765/>. Stop it with Ctrl+C.

| Option | Default | What it does |
| --- | --- | --- |
| `--host ADDR` | `127.0.0.1` | Sets the address to listen on. The default accepts connections from this computer only. Any other address asks for the user name `tracewipe` and the password printed when the server starts. The connection is not encrypted, so use another address only on a network you trust. |
| `--port N` | `8765` | Sets the port to listen on. |
| `--output-dir PATH` | `output` in the folder you start it from | Sets the folder where cleaned files are saved when the server starts. You can change it later in the interface. See [Choosing the output folder](#choosing-the-output-folder). |
| `--repo PATH` | bundled copy | Uses another watermarks-remover installation. See [How it works](how-it-works.md#watermarks-remover). |
| `--no-browser` | off | Does not open a browser window on start. |

## Optional components

The labels at the top right show the optional components and whether each one is available. A green dot means it is in use. A gray dot means it is not installed. TraceWipe works without it, and [Getting started](getting-started.md#optional-components) explains how to add it. A yellow dot on **watermarks-remover** means the bundled copy could not be loaded, so the C2PA and AI provenance checks are off.

## Adding files and text

The input panel is on the left, and the result of the selected item is on the right.

- **Files** tab: drop one or more files onto the upload area, or select it to browse. Cleaning starts as soon as the upload finishes.
- **Paste an image (Ctrl+V)**: open this section under the upload area and paste an image from the clipboard. It is cleaned straight away. Clipboard images contain pixels only, so upload the original file if you want to check its metadata.
- **Paste text** tab: paste or type text, then select **Clean text**.

For images, **Image output** keeps the input format (**Same**) or converts to PNG, JPEG or WebP. PNG is lossless. **Quality**, from 40 to 100, sets the compression for JPEG and WebP and is hidden when PNG is selected. These settings apply to files added after you change them.

The interface opens in dark mode. The button at the top right switches between light and dark mode. To open it in light mode, add `?__theme=light` to the address, for example `http://127.0.0.1:8765/?__theme=light`.

## Choosing the output folder

The **Output folder** field in the input panel shows where cleaned files are saved. It starts with the `output` folder inside the folder you started TraceWipe from, or the folder given with `--output-dir`.

To save somewhere else, type or paste a folder path into the field and press Enter, or select **Browse…** to choose a folder in a dialog on your computer. A folder that does not exist yet is created. If the path cannot be used, for example because it points to a file or you cannot write to it, a message explains why and the previous folder stays in use.

The new folder applies to files added after the change, in every browser tab that has the interface open. It lasts until the server stops. The next start uses `--output-dir` or the default again.

The folder can be changed only when the interface listens on this computer, which is the default. When you start it with another `--host` address, the field is read-only and the folder stays as set by `--output-dir`, so people on the network cannot make TraceWipe write to other folders. **Browse…** is hidden when Python's Tk support is not installed. Type the path instead.

## The queue

Files are cleaned one at a time. Each result is added to the **Queue** under the input panel, marked with its status. Select an entry to show its result again, or select **Clear** to empty the queue.

| Status | Marker | What it means |
| --- | --- | --- |
| Clean | ✅ | Nothing detectable remains, and every part of the file was inspected. |
| Partly checked | ❔ | Nothing detectable remains in the parts that were inspected, but some content could not be inspected, for example an embedded image in an unsupported format, or a check could not run because watermarks-remover did not load. |
| Residual data | ⚠ | Some items can still be detected in the cleaned file. |
| Failed | ❌ | The file could not be processed. The reason is shown. |

## Reading a result

| Section | What it shows |
| --- | --- |
| Summary | The verdict, the file size before and after, how long it took, where the file was saved and the limitations for this file type. |
| Cleaned file | A download link for the cleaned file. |
| Before ⟷ After | For images, a slider that compares the original and the cleaned image. For text, the original with each hidden or replaced character marked, for example `⟨ZWSP⟩`, next to the cleaned text. |
| Findings | Every item found in the original, marked as removed or still present, and every part that could not be inspected. |
| Technical details | A property-by-property comparison, including hashes, metadata counts, the ICC profile and the JPEG encoder fingerprint. Below the table are the cleaning steps that ran, the steps that did not run, and any notes. |

The findings come from inspecting the saved file again, not from the cleaning step's own log.

## Saved files

TraceWipe writes to the output folder only, and does not know which folder an uploaded file came from. If you also select the file under **Cleaned file**, your browser saves another copy in its own download location.

Cleaned files are saved as `<name>.clean.<ext>` in the output folder. If that name is taken, a number is added, as in `<name>.clean-1.<ext>` and `<name>.clean-2.<ext>`. Existing files are never overwritten, and a file appears in the output folder only once it is complete.

## Temporary files

Uploads, previews and download copies are kept in a working folder inside your system's temporary folder. Files older than one hour are deleted, and the whole folder is deleted when you stop the server with Ctrl+C.

If the server ends in another way, for example when its window is closed or the computer loses power, the folder stays on disk, including the original files you uploaded. TraceWipe deletes it the next time the web interface starts, unless the server that left it was started less than a minute before.

TraceWipe keeps the working folder to about 2 GB. When it is full, the previews and download copies of the oldest results are deleted first. Their cleaned files stay in the output folder. If that does not free enough space, new uploads and cleaning are refused until older files are deleted or the server is restarted. The folder can go over the limit by the size of the results of the file being cleaned. Up to 20 requests can wait to be processed. The output folder has no size limit.

Results whose previews were deleted stay in the **Queue**, and their cleaned files stay in the output folder.

## HTTP API

The interface also serves an HTTP API on the same address. You can call it with the `gradio_client` package.
