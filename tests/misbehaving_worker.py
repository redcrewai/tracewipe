import faulthandler
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any
from tracewipe import worker_main


def clean(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    name = request["name"]
    if name.startswith("crash"):
        faulthandler._sigsegv()
    if name.startswith("exit"):
        os._exit(0)
    if name.startswith("hang"):
        child = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(60)"])
        Path(request["path"]).with_name("pids").write_text(
            f"{os.getpid()} {child.pid}")
        (Path(request["temp"]) / "private").write_text("x")
        time.sleep(60)
    if name.startswith("memory"):
        blocks = [b"x" * 2 ** 26 for _ in range(48)]
        return len(blocks)
    if name.startswith("noise"):
        print("not a reply")
        os.write(1, b"not a reply\n")
    result = worker_main.pipeline.process(
        Path(request["job"]), Path(request["path"]), name, request["fmt"],
        request["quality"], repo)
    if name.startswith("garbage"):
        result["label"] = "SEND GARBAGE"
    if name.startswith("outside"):
        result["out"] = request["path"]
    if name.startswith("type"):
        result["ext"] = "/../../x.exe"
    if name.startswith("partial"):
        del result["facts"]
    return result


def slow(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    if "hang" in request["path"]:
        time.sleep(60)
    if "slow" in request["path"]:
        time.sleep(2.5)
    return worker_main.scan.classify(Path(request["path"]))


def slow_image(repo: ModuleType | None, request: dict[str, Any]) -> Any:
    if "crash" in request["path"]:
        faulthandler._sigsegv()
    if "hang" in request["path"]:
        time.sleep(60)
    return real_actions[request["action"]](repo, request)


def dumps(reply: Any, **options: Any) -> str:
    if "SEND GARBAGE" in str(reply):
        return "[" * 200_000
    return json_dumps(reply, **options)


json_dumps = json.dumps
if __name__ == "__main__":
    real_actions = dict(worker_main.ACTIONS)
    worker_main.ACTIONS["clean"] = clean
    worker_main.ACTIONS["classify"] = slow
    worker_main.ACTIONS["detect"] = slow_image
    worker_main.ACTIONS["image"] = slow_image
    worker_main.json.dumps = dumps
    worker_main.main()
