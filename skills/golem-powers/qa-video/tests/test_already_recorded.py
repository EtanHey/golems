"""The places gems.md names for already-recorded streams must stay the real ones."""
import os
from pathlib import Path
import plistlib
import re
import subprocess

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
    channel, quality = arguments[script + 1:]
    # Run the guard's own argument and live-check code with the job's arguments; yt-dlp only records.
    guard = (REPO / GUARD).read_text()
    parse = re.findall(r'^(?:CHANNEL|QUALITY)=.*$', guard, re.M)
    check = re.search(r'^check_live\(\) \{\n.*?^\}$', guard, re.M | re.S)
    assert len(parse) == 2 and check
    stub = 'yt-dlp() { echo "${@: -1}" >&3; return 1; }'
    body = '\n'.join([*parse, stub, check.group(0), 'check_live', 'echo "quality=$QUALITY" >&3'])
    out = subprocess.run(['bash', '-c', f'exec 3>&1\n{body}', 'guard', channel, quality],
                         capture_output=True, text=True, check=True, env={'PATH': os.defpath}).stdout.split()
    assert out[0] == f'https://www.twitch.tv/{channel}'
    is_quality = re.compile(r'best|worst|audio_only|\d+p\d*').fullmatch
    assert is_quality(out[-1].removeprefix('quality=')) and not is_quality(channel)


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
    receipt = re.search(r"COMPLETION_RECEIPT = '([^']+)'", contract)
    assert receipt and f'`{receipt.group(1)}`' in text


def test_kept_recording_names_match_the_retention_code():
    retention = (REPO / 'scripts/stalker/stalker-media-retention.mjs').read_text()
    names = re.search(r'RAW_NAMES = new Set\(\[(.*?)\]\)', retention)
    videos = re.findall(r"'(video\.[a-z0-9]+)'", names.group(1)) if names else []
    assert videos and all(f'`{name}`' in section() for name in videos)


def test_download_step_comes_after_the_check():
    text = GEMS.read_text()
    assert text.index('## Already recorded?') < text.index('yt-dlp')
