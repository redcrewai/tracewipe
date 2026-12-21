import os

os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"

__version__ = "1.1.0"
