"""The default must stop before shell inference and name native attachments."""
from image_fixture import PNG
from pathlib import Path
import subprocess
import sys
import os

SKILL = Path(__file__).resolve().parents[1]


def test_visible_t3_contract_on_every_entry():
    for file in ['SKILL.md', 'agents/visual-gatherer.md', 'agents/qa-video-runner.md']:
        text = (SKILL / file).read_text()
        for required in ['delegate_task', 'claude.subagent.cheap', 't3_thread_send_attachments']:
            assert required in text, (file, required)
        assert 'run ../scripts/visual-batch.py' not in text
        assert 'else `visual-batch.py`' not in text


def test_gather_stops_without_launching_shell_reader(tmp_path):
    result = subprocess.run(['bash', str(SKILL/'scripts/default.sh'), 'gather', str(tmp_path)],
                            capture_output=True, text=True)
    assert result.returncode == 3
    assert 'NEEDS_READERS' in result.stderr
    assert 'delegate_task' in result.stderr
    assert not (tmp_path/'logs').exists()


def test_batch_requires_explicit_legacy_helper(tmp_path):
    image = tmp_path/'frame.png'
    image.write_bytes(PNG)
    trap = tmp_path/'bin'
    trap.mkdir()
    for name in ['claude', 'agy']:
        cli = trap/name
        cli.write_text('#!/bin/sh\nexit 98\n')
        cli.chmod(0o700)
    env = {**os.environ, 'PATH': str(trap)+os.pathsep+os.environ['PATH']}
    result = subprocess.run([sys.executable, str(SKILL/'scripts/visual-batch.py'),
        '--workdir', str(tmp_path/'work'), '--question', 'facts', str(image)],
        capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert 'explicit --helper' in result.stderr
    assert not (tmp_path/'helper-receipts').exists()
