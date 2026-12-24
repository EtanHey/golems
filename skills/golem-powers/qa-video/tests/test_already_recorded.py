"""The places gems.md names for already-recorded streams must stay the real ones."""
from pathlib import Path
import plistlib
import re

REPO = Path(__file__).resolve().parents[4]
GEMS = REPO / 'skills/golem-powers/qa-video/workflows/gems.md'
GUARD = 'scripts/stalker/stalker-live-guard.sh'
PLIST = 'launchd/com.golems.stalker-live-guard.plist'


def section():
    match = re.search(r'^## Already recorded\?\n(.*?)^## ', GEMS.read_text(), re.M | re.S)
    assert match, 'gems.md has no "Already recorded?" section'
    return match.group(1)


def test_followed_channel_is_where_the_section_says():
    assert PLIST in section()
    arguments = plistlib.loads((REPO / PLIST).read_bytes())['ProgramArguments']
    script = next(i for i, a in enumerate(arguments) if a.endswith(GUARD))
    assert re.fullmatch(r'[A-Za-z0-9_]+', arguments[script + 1])


def test_output_folder_is_where_the_section_says():
    text = section()
    assert GUARD in text
    log_dir = re.search(r'^LOG_DIR="\$\{ROOT\}/(.+)"$', (REPO / GUARD).read_text(), re.M)
    assert log_dir, 'the guard no longer sets LOG_DIR under the checkout'
    assert f'`{log_dir.group(1)}/<channel>-<date>-<time>/`' in text


def test_finished_files_match_the_run_contract():
    text = section()
    contract = (REPO / 'scripts/stalker/stalker-run-contract.mjs').read_text()
    required = set(re.findall(r"requiredFile\(runDir, '([a-z]+\.md)'", contract))
    assert required and all(f'`{name}`' in text for name in required)


def test_download_step_comes_after_the_check():
    text = GEMS.read_text()
    assert text.index('## Already recorded?') < text.index('yt-dlp')
