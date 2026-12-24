"""Runs the real scripts/fleet/disk-keeper.py, and through it the real remover and slot tool, in a synthetic home.

Three stand-ins only: free space (free.json in the fixture folder), the passwd home the remover asks for, and
constants a test shortens. The keeper starts this file again as its child, so the stand-ins hold there too.
"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys

SCRIPTS = Path(__file__).resolve().parents[2]
FIXTURE = Path(os.environ['DISK_KEEPER_FIXTURE'])


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def remover(argv):
    module = load('guarded_remove', SCRIPTS / 'guarded-remove')
    module.passwd_home = lambda: os.environ['HOME']
    stale = FIXTURE / 'change-before-apply'  # a file that gets new content between the preview and the apply
    if '--apply' in argv and stale.exists():
        Path(stale.read_text()).write_text('changed after the preview')
    return module.main(argv)


def keeper(argv):
    module = load('disk_keeper', SCRIPTS / 'fleet/disk-keeper.py')
    for name, value in json.loads((FIXTURE / 'constants.json').read_text()).items():
        assert hasattr(module, name), name
        setattr(module, name, value)
    module.SELF = [*module.PYTHON, __file__]
    module.REMOVER = [*module.PYTHON, __file__, 'remover']

    def disk(home):
        """{"free": GiB, "total": GiB, "gains": {path: GiB that its removal frees}}"""
        state = json.loads((FIXTURE / 'free.json').read_text())
        gained = sum(size for path, size in state.get('gains', {}).items() if not os.path.exists(path))
        return int((state['free'] + gained) * module.GIB), int(state['total'] * module.GIB)

    module.disk = disk
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return module.main(argv)


if __name__ == '__main__':
    sys.exit(remover(sys.argv[2:]) if sys.argv[1:2] == ['remover'] else keeper(sys.argv[1:]))
