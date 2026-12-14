"""RED→GREEN replay for the plan-council conservative merge law."""

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("plan_council_bias", ROOT / "council_bias.py")
bias = importlib.util.module_from_spec(spec)
sys.modules["plan_council_bias"] = bias
spec.loader.exec_module(bias)


def test_conservative_non_family_read_governs_merge():
    report = bias.analyze_directory(ROOT / "fixtures" / "ballots-red", author_family="fable")
    lane = next(row for row in report["lanes"] if row["lane"] == "3d migration ledger")
    assert lane["scores"] == {"opus": 3.0, "sol": 4.2, "fable": 8.0}
    assert lane["conservative_non_family"] == 3.0
    assert lane["same_family_delta"] == 5.0
    assert lane["bias_flag"] is True


def test_two_point_delta_is_flagged_inclusively():
    report = bias.analyze_directory(ROOT / "fixtures" / "ballots-red", author_family="fable")
    lane = next(row for row in report["lanes"] if row["lane"] == "boundary lane")
    assert lane["same_family_delta"] == 2.0
    assert lane["bias_flag"] is True


def test_bad_declared_merge_causes_nonzero_exit():
    report = bias.analyze_directory(ROOT / "fixtures" / "ballots-red", author_family="fable")
    assert report["bad_merges"] == ["3d migration ledger"]
    assert bias.main([str(ROOT / "fixtures" / "ballots-red"), "--author-family", "fable"]) == 1


def test_green_bias_directory_is_clean_and_exits_zero():
    report = bias.analyze_directory(ROOT / "fixtures" / "ballots-green", author_family="fable")
    assert report["bad_merges"] == []
    assert not any(row["bias_flag"] for row in report["lanes"])
    assert bias.main([str(ROOT / "fixtures" / "ballots-green"), "--author-family", "fable"]) == 0


def test_lane_names_are_merged_case_insensitively(tmp_path):
    ballots = {
        "r1.md": "| Lane | Score | Merged |\n|---|---:|---:|\n| W3 Preconditions | 4 | 4 |\n\n— R1 · opus · Claude Code\n",
        "r2.md": "| Lane | Score | Merged |\n|---|---:|---:|\n| w3 preconditions | 5 | 4 |\n\n— R2 · sol · Codex\n",
        "r3.md": "| Lane | Score | Merged |\n|---|---:|---:|\n| W3 preconditions | 7 | 4 |\n\n— R3 · fable · Claude CLI\n",
    }
    for name, content in ballots.items():
        (tmp_path / name).write_text(content)
    report = bias.analyze_directory(tmp_path, author_family="fable")
    assert len(report["lanes"]) == 1
    assert report["lanes"][0]["scores"] == {"opus": 4.0, "sol": 5.0, "fable": 7.0}
    assert report["lanes"][0]["conservative_non_family"] == 4.0


def test_real_ballots_produce_measured_bias_table():
    report = bias.analyze_directory(ROOT / "fixtures" / "real-ballots", author_family="fable")
    ledger = next(row for row in report["lanes"] if row["lane_key"] == "3d")
    assert ledger["scores"] == {"opus": 3.0, "sol": 4.2, "fable": 8.0}
    assert ledger["conservative_non_family"] == 3.0
    assert ledger["same_family_delta"] == 5.0


# AIDEV-NOTE: three-seat council. The R4 Neon seat is vacant (owner ruling 2026-12-01: Antigravity is not
# for council seats). Family = model family: opus, sol and fable; Fable stays its own declared family, so an
# Opus author's merge is min(sol, fable). Run through the real CLI.
import subprocess


def _three_seat(tmp_path, merged):
    seats = [("r1.md", 9, "— R1 · opus · Claude Code"), ("r2.md", 8, "— R2 · sol · Codex"),
             ("r3.md", 3, "— R3 · fable · Claude CLI")]
    for name, score, signature in seats:
        (tmp_path / name).write_text(
            f"| Lane | Score | Merged |\n|---|---:|---:|\n| W3 preconditions | {score} | {merged} |\n\n{signature}\n")
    return tmp_path


def _cli(directory, author_family):
    return subprocess.run([sys.executable, str(ROOT / "council_bias.py"), str(directory), "--author-family", author_family],
                          capture_output=True, text=True)


def test_three_seat_harvest_for_an_opus_author(tmp_path):
    result = _cli(_three_seat(tmp_path, merged=3), "opus")
    assert result.returncode == 0, result.stdout + result.stderr
    header = result.stdout.splitlines()[0]
    assert "| opus |" in header and "neon" not in header
    lane = bias.analyze_directory(tmp_path, author_family="opus")["lanes"][0]
    assert lane["scores"] == {"opus": 9.0, "sol": 8.0, "fable": 3.0}
    assert lane["conservative_non_family"] == 3.0  # min(sol 8, fable 3): Fable is its own family
    assert lane["same_family_delta"] == 6.0 and lane["bias_flag"] is True


def test_fable_author_merges_over_opus_and_sol(tmp_path):
    result = _cli(_three_seat(tmp_path, merged=8), "fable")
    assert result.returncode == 0, result.stdout + result.stderr
    assert bias.analyze_directory(tmp_path, author_family="fable")["lanes"][0]["conservative_non_family"] == 8.0


def test_a_merge_that_drops_the_fable_seat_is_rejected(tmp_path):
    # Declaring sol's 8 alone for an Opus author would silently drop R3; the CLI refuses it.
    result = _cli(_three_seat(tmp_path, merged=8), "opus")
    assert result.returncode == 1 and "Invalid merge source" in result.stdout


def test_ambiguous_claude_author_family_fails_closed(tmp_path):
    # "claude" names a vendor with two council families (opus, fable); guessing would let the
    # author's own family into the merge. Refuse and name the families instead.
    result = _cli(_three_seat(tmp_path, merged=3), "claude")
    assert result.returncode == 2
    assert "opus" in result.stdout and "fable" in result.stdout
    assert "neon" not in result.stdout


# AIDEV-NOTE: the R4 seat is vacant. Every Gemini signature, the old prescribed `— R4 · gemini · Antigravity`
# and every Neon name included, has no council family: the CLI exits 2 and names the vacancy. On the
# 2026-11-24 code these Neon signatures counted as a fourth family and the CLI exited 0.
_GEMINI_SIGNATURES = ["gemini", "neon", "gemini-4-neon", "gemini-pro-orchestrator-neon", "Gemini 4 Neon (High)",
                      "gemini-flash", "gemini-4-argon", "gemini-4-hydrogen", "gemini-pro", "gemini 3.1 pro"]


def _with_r4(tmp_path, family):
    directory = tmp_path / family.replace(" ", "_").replace("(", "").replace(")", "")
    directory.mkdir()
    _three_seat(directory, merged=3)
    (directory / "r4.md").write_text(
        f"| Lane | Score | Merged |\n|---|---:|---:|\n| W3 preconditions | 9 | 3 |\n\n— R4 · {family} · Antigravity\n")
    return directory


def test_a_neon_or_gemini_r4_ballot_is_refused_because_the_seat_is_vacant(tmp_path):
    for family in _GEMINI_SIGNATURES:
        result = _cli(_with_r4(tmp_path, family), "opus")
        assert result.returncode == 2, (family, result.stdout)
        assert "R4 Neon/Gemini seat is vacant" in result.stdout, (family, result.stdout)


# AIDEV-NOTE: Codex r1 on #1454: the merge gate grouped by family and dropped seat identity, so a missing R3,
# a non-Gemini R4 or a family on the wrong seat still exited 0 with a merged score. It now needs exactly one
# signature per ballot and exactly the pairs R1 opus, R2 sol, R3 fable.
def _ballot(directory, name, score, signature):
    (directory / name).write_text(
        f"| Lane | Score | Merged |\n|---|---:|---:|\n| W3 preconditions | {score} | 3 |\n\n{signature}\n")


def test_a_missing_r3_is_refused(tmp_path):
    _ballot(tmp_path, "r1.md", 9, "— R1 · opus · Claude Code")
    _ballot(tmp_path, "r2.md", 8, "— R2 · sol · Codex")
    result = _cli(tmp_path, "opus")
    assert result.returncode == 2, result.stdout
    assert "missing R3" in result.stdout


def test_a_non_gemini_r4_is_refused(tmp_path):
    _three_seat(tmp_path, merged=1)
    _ballot(tmp_path, "r4.md", 1, "— R4 · fable · Claude CLI")
    result = _cli(tmp_path, "opus")
    assert result.returncode == 2, result.stdout
    assert "R4 is not a council seat" in result.stdout


def test_r4_replacing_r3_is_refused(tmp_path):
    _ballot(tmp_path, "r1.md", 9, "— R1 · opus · Claude Code")
    _ballot(tmp_path, "r2.md", 8, "— R2 · sol · Codex")
    _ballot(tmp_path, "r4.md", 1, "— R4 · fable · Claude CLI")
    result = _cli(tmp_path, "opus")
    assert result.returncode == 2 and "R4 is not a council seat" in result.stdout, result.stdout


def test_a_seat_family_mismatch_is_refused(tmp_path):
    _ballot(tmp_path, "r1.md", 9, "— R1 · opus · Claude Code")
    _ballot(tmp_path, "r2.md", 3, "— R2 · fable · Claude CLI")
    _ballot(tmp_path, "r3.md", 8, "— R3 · sol · Codex")
    result = _cli(tmp_path, "opus")
    assert result.returncode == 2, result.stdout
    assert "seat/family mismatch: R2 is the sol seat, signed fable" in result.stdout


# AIDEV-NOTE: Codex r2 on #1454: the family came from the whole signature, so the Codex harness field turned any
# declared family on R2 into "sol". The middle field alone is the declared family now.
def _r2_signed(tmp_path, family):
    directory = tmp_path / re.sub(r"[^a-z0-9]+", "_", family.casefold())
    directory.mkdir()
    _ballot(directory, "r1.md", 9, "— R1 · opus · Claude Code")
    _ballot(directory, "r2.md", 1, f"— R2 · {family} · Codex")
    _ballot(directory, "r3.md", 3, "— R3 · fable · Claude CLI")
    return directory


def test_a_wrong_declared_family_beside_a_codex_harness_is_a_mismatch(tmp_path):
    for family in ("opus", "gpt-6.1-terra", "codex", "gpt-6-luna", "claude"):
        result = _cli(_r2_signed(tmp_path, family), "opus")
        assert result.returncode == 2, (family, result.stdout)
        assert f"seat/family mismatch: R2 is the sol seat, signed {family}" in result.stdout, (family, result.stdout)


def test_sol_and_astra_spellings_in_the_middle_field_sign_r2(tmp_path):
    # R2 runs codex.implement, which moved from Sol to gpt-6.3-astra (owner ruling 2026-12-14).
    for family in ("sol", "gpt-6.1-sol", "gpt-6.2-sol", "Sol (gpt-6.2-sol)", "gpt-6.3-astra", "Astra (gpt-6.3-astra)"):
        report = bias.analyze_directory(_r2_signed(tmp_path, family), author_family="opus")
        assert report["lanes"][0]["scores"] == {"opus": 9.0, "sol": 1.0, "fable": 3.0}, family


# AIDEV-NOTE: #1576 review r1 B4: the Astra alias was matched before the conflict check, so a middle field that
# also names another family or model merged as sol. Review r2 B4: a model outside the token map (Spark, Daybreak
# Blue) vanished before that check, so `Astra (gpt-5.3-codex-spark)` still merged as sol. Every word in the field
# must now be the one family, a vendor word that family allows, or a version number. Run through the real CLI on
# the three-seat fixture (declared merge 3, author opus) with only R2's middle field changed.
def _r2_cli(tmp_path, family):
    directory = tmp_path / re.sub(r"[^a-z0-9]+", "_", family.casefold())
    directory.mkdir()
    _three_seat(directory, merged=3)
    r2 = directory / "r2.md"
    r2.write_text(r2.read_text().replace("— R2 · sol · Codex", f"— R2 · {family} · Codex"))
    return _cli(directory, "opus")


def test_an_astra_alias_beside_another_family_or_model_is_refused(tmp_path):
    accepted, outcomes = [], {}
    for family in ("Astra (gpt-5.3-codex-spark)", "Astra (Daybreak Blue)", "Astra (gpt-6.1-terra)",
                   "Opus (Astra fallback)", "gpt-6-luna / Astra", "gpt-5.3-codex-spark"):
        result = _r2_cli(tmp_path, family)
        outcomes[family] = result.returncode
        if result.returncode != 2 or f"seat/family mismatch: R2 is the sol seat, signed {family}" not in result.stdout:
            accepted.append(f"{family}: exit {result.returncode}")
    assert accepted == [], f"conflicting R2 signatures accepted: {accepted}"
    assert outcomes == dict.fromkeys(outcomes, 2)


def test_a_single_family_astra_or_sol_field_is_accepted_by_the_cli(tmp_path):
    for family in ("Astra (gpt-6.3-astra)", "Codex (gpt-6.3-astra)", "Sol (gpt-6.2-sol)"):
        result = _r2_cli(tmp_path, family)
        assert result.returncode == 0, (family, result.stdout + result.stderr)


def test_historical_real_ballot_spellings_are_listed_explicitly():
    assert sorted(bias._HISTORICAL_SIGNATURES.values()) == ["fable", "opus", "sol"]
    for path in sorted((ROOT / "fixtures" / "real-ballots").glob("*.md")):
        assert bias.parse_ballot(path)["seat"] in {"R1", "R2", "R3"}, path


def test_a_ballot_with_two_signatures_is_refused(tmp_path):
    _three_seat(tmp_path, merged=3)
    (tmp_path / "r3.md").write_text("| Lane | Score |\n|---|---:|\n| W3 preconditions | 3 |\n\n"
                                    "— R3 · fable · Claude CLI\n— R1 · opus · Claude Code\n")
    result = _cli(tmp_path, "opus")
    assert result.returncode == 2 and "exactly one seat signature, found 2" in result.stdout, result.stdout


def test_a_duplicate_seat_is_refused(tmp_path):
    _three_seat(tmp_path, merged=3)
    _ballot(tmp_path, "r3b.md", 4, "— R3 · fable · Claude CLI")
    result = _cli(tmp_path, "opus")
    assert result.returncode == 2 and "duplicate R3" in result.stdout, result.stdout


def test_a_gemini_signature_on_any_seat_number_is_refused(tmp_path):
    # Relabelling a Gemini ballot as R3 does not seat it either.
    (tmp_path / "r1.md").write_text("| Lane | Score |\n|---|---:|\n| W3 preconditions | 9 |\n\n— R1 · opus · Claude Code\n")
    (tmp_path / "r3.md").write_text("| Lane | Score |\n|---|---:|\n| W3 preconditions | 9 |\n\n— R3 · gemini-4-neon · Claude CLI\n")
    result = _cli(tmp_path, "sol")
    assert result.returncode == 2 and "vacant" in result.stdout
