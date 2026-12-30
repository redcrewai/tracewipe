# Privacy and network use

TraceWipe does not send telemetry, usage statistics or file contents to any service. All inspection and cleaning runs on your computer, and the web interface loads all of its pages, scripts, styles and fonts from the local server.

- Gradio usage analytics, the Gradio version check and Hugging Face Hub telemetry are turned off when the `tracewipe` package is imported, by setting `GRADIO_ANALYTICS_ENABLED=False` and `HF_HUB_DISABLE_TELEMETRY=1`.
- The command-line tools make no network connections, with the one exception below.
- If the `WATERMARKS_SYNTHID_SCORER_URL` environment variable is set, `tracewipe-detect --synthid-dir` sends images to that address for SynthID scoring. The variable is not set by default, and cleaning never scores images.
- ExifTool and c2patool, when installed, run as separate programs. Their own documentation describes their network behavior. An image can name web addresses in its C2PA record, and c2patool may contact them.
- The RedCrew link and the guide link at the top of the web interface open https://redcrew.ai and https://docs.redcrew.ai only when you select them.

The web interface listens on `127.0.0.1` unless you choose another address with `--host`. On that default address it answers only requests addressed to `127.0.0.1` or `localhost`, so a website cannot reach it through a host name of its own. On every address, it refuses requests sent by other websites and cannot be shown inside another page. Other websites can only link to its start page. It relies on information that current browsers send with each request.

The web interface keeps no history of its runs in your browser. Version 1.1.1 and earlier did, and [The web interface](web-interface.md#temporary-files) explains how those records are deleted.

The web interface asks for the user name `tracewipe` and a password, which is new each time the server starts and is printed in the terminal. On the default address, this keeps out other accounts on the same computer. Anyone with the password can use the interface and download the cleaned files. The connection is not encrypted, so use another address only on a network you trust.
