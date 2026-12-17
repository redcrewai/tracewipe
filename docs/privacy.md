# Privacy and network use

TraceWipe does not send telemetry, usage statistics or file contents to any service. All inspection and cleaning runs on your computer, and the web interface loads all of its pages, scripts, styles and fonts from the local server.

- Gradio usage analytics, the Gradio version check and Hugging Face Hub telemetry are turned off when the `tracewipe` package is imported, by setting `GRADIO_ANALYTICS_ENABLED=False` and `HF_HUB_DISABLE_TELEMETRY=1`.
- The command-line tools make no network connections, with the one exception below.
- If the `WATERMARKS_SYNTHID_SCORER_URL` environment variable is set, `tracewipe-detect --synthid-dir` sends images to that address for SynthID scoring. The variable is not set by default, and cleaning never scores images.
- ExifTool and c2patool, when installed, run as separate programs. Their own documentation describes their network behavior.
- The RedCrew link at the top of the web interface opens https://redcrew.ai only when you select it.

The web interface listens on `127.0.0.1` unless you choose another address with `--host`. It has no login, so anyone who can reach the address can use it and download the cleaned files.
