"""Resolve the runtime before changing HOME, including for env-node children."""
import os
import shutil
import subprocess
from functools import lru_cache


@lru_cache(maxsize=1)
def real_node():
    env = {key: os.environ[key] for key in ("HOME", "PATH") if key in os.environ}
    return subprocess.check_output(["node", "-p", "process.execPath"], env=env, text=True).strip()


def node_path():
    path = os.environ["PATH"]
    node = real_node()
    if os.path.samefile(shutil.which("node"), node):
        return path
    return os.path.dirname(node) + os.pathsep + path
