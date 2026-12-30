"""The gems note's required sections stay required in the workflow and the agent contract.

Behaviour is measured by the eval in the PR body; this guards the text from silent removal.
"""
import re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
REQUIRED = ('Set up early, paid off later', 'New products introduced', 'Coming / watch list')


def flat(text):
    return ' '.join(text.split())


def step7():
    text = (SKILL/'workflows/gems.md').read_text()
    start = re.search(r'^7\. Produce a structured gems note\b', text, re.M)
    assert start, 'step 7 heading not found'
    end = re.search(r'^8\. ', text[start.end():], re.M)
    assert end, 'step 8 not found after step 7'
    return flat(text[start.start():start.end() + end.start()])


def setup_section():
    section = step7()
    start = section.index('**Set up early, paid off later.**')
    return section[start:section.index('**New products introduced.**', start)]


def test_step7_marks_every_section_required():
    section = step7()
    assert 'Every section below is **required**' in section
    for name in REQUIRED:
        assert f'**{name}.**' in section, name


def test_setup_payoff_rows_carry_their_own_evidence():
    section = setup_section()
    assert "the setup's timecode" in section
    assert "the payoff's timecode" in section
    assert 'a frame with `pts_s`' in section
    assert 'or `no payoff found`' in section
    assert 'Never invent a setup' in section
    assert 'A plain example used to illustrate a point is not a setup.' in section


def test_watch_list_never_guesses_upstream_state():
    section = step7()
    assert '`not found upstream` is a valid row' in section
    assert 'write `not looked up` and the reason, never a guessed state' in section


def test_rows_never_claim_unread_frames():
    assert 'Rows come from the transcript and the frames actually read' in step7()
    notes = flat((SKILL/'workflows/gems.md').read_text())
    assert 'and for the upstream lookups of the Coming / watch list' in notes


def test_agent_contract_names_the_required_sections():
    agent = flat((SKILL/'agents/video-gems.md').read_text())
    for name in REQUIRED:
        assert f'**{name}**' in agent, name
