# Security Policy

## Reporting a vulnerability

Do not report vulnerabilities in public issues. Use GitHub's private reporting. Open the **Security** tab of this repository and choose **Report a vulnerability**, or go to <https://github.com/redcrewai/tracewipe/security/advisories/new>. If you cannot use GitHub, email <security@redcrew.ai>.

Include the installed version (`python -m pip show tracewipe`), the steps to reproduce the problem and what an attacker could gain. You will get a first reply within a week. Fixes are released as soon as they are ready, and reporters are credited in the advisory unless they ask otherwise.

## What counts as a vulnerability

- A crafted file that makes TraceWipe run code, read or write files outside its input and output folders, or hang or use up memory.
- A way to make TraceWipe report a file as clean while it still holds metadata of a type TraceWipe says it removes.
- A way to make TraceWipe change or delete the original file, or overwrite an existing file in the output folder.
- A way for another computer to reach the web interface, or the files it holds, when it listens on the default address `127.0.0.1`.
- A way to use the web interface without its password.

The web interface asks for the password printed when the server starts. On its default address, it accepts connections from this computer only. Everyone with the password can use the interface and download the cleaned files, and the connection is not encrypted. This is expected behavior, not a vulnerability.

Files are opened in a separate process with limits on time and memory. The process has the same rights as the user who started TraceWipe, so it is not a sandbox: a file that takes control of it could reach that user's files and network. Open files you suspect are malicious in a virtual machine or a container.

Metadata that TraceWipe does not handle yet is usually a missing feature, not a vulnerability. Report it as an issue.

## Supported versions

Only the latest release receives security fixes.

## Samples

Never attach files that contain real personal information to an issue or advisory. Share a small file built to reproduce the problem, or a SHA-256 hash and a description.
