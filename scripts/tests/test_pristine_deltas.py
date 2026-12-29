import argparse
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("pristine", ROOT / "scripts/ci/pristine-harness.py")
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def capture(text):
    return {"exit": 0, "stdout": harness.b64(text.encode()), "stderr": "", "files": {}}


def delta(result, **hashes):
    return {"case": "example", "reason": "intentionaldefaultchange", "authority": "golems#1",
            "candidate_sha256": hashes or {"darwin": harness.capture_digest(result)}}


def check(base, actual, declarations):
    return harness.compare_captures({"example": base}, {"example": actual}, declarations, "darwin")


@pytest.mark.parametrize("mutation,diagnostic", [
    ("none", ""), ("launcher", "launcher goldens differ"), ("python", "Python goldens differ"),
    ("candidate", "undeclared difference"), ("delta", "stale delta"),
])
def test_combined_pristine_verdicts(tmp_path, monkeypatch, capsys, mutation, diagnostic):
    cases = [{"id": "example", "target": "parser"}, {"id": "cli", "target": "launcher"}]
    baseline = {"example": capture("base"), "cli": capture("launcher")}
    candidate = dict(baseline)
    expected = {"example": baseline["example"], "cli": harness.fingerprint(baseline["cli"])}
    if mutation == "launcher":
        expected["cli"]["exit"] = 1
    if mutation == "python":
        expected["example"] = capture("different")
    if mutation == "candidate":
        candidate["example"] = capture("different")
    monkeypatch.setattr(harness, "GOLDENS", tmp_path / "goldens.json")
    harness.GOLDENS.write_text(json.dumps({"base": harness.BASE, "results": expected}))
    monkeypatch.setattr(harness, "DELTA_PATH", Path("deltas.json"))
    if mutation == "delta":
        (tmp_path / harness.DELTA_PATH).write_text(json.dumps([delta(candidate["example"])]))
    monkeypatch.setattr(harness, "make_base", lambda path: None)
    monkeypatch.setattr(harness, "validate_baseline", lambda cases, measured: None)
    commands = ("check", "verify-goldens", "check-and-verify")
    for action in commands:
        args = argparse.Namespace(action=action, candidate_root=tmp_path)
        verifies = action != "check"
        checks = action != "verify-goldens"
        stale = mutation == "python" or (mutation == "launcher" and verifies)
        with patch.object(harness, "execute", side_effect=[baseline, candidate]) as execute:
            if stale:
                with pytest.raises(SystemExit) as error:
                    harness.run_locked(args, argparse.ArgumentParser(), cases, tmp_path)
                assert error.value.code == 2
            else:
                rc = harness.run_locked(args, argparse.ArgumentParser(), cases, tmp_path)
                assert rc == int(checks and mutation in ("candidate", "delta"))
            trees = [call.args[1] for call in execute.call_args_list]
            assert trees == [tmp_path / "base"] + ([tmp_path.resolve()] if checks and not stale else [])
        output = capsys.readouterr()
        if stale or (checks and mutation in ("candidate", "delta")):
            assert diagnostic in output.err
        if verifies and not stale:
            assert "GOLDENS PASS 2" in output.out


def test_undeclared_difference_fails():
    failures, used = check(capture("base"), capture("candidate"), [])
    assert used == 0 and "undeclared" in failures[0]


def test_exact_declaration_passes():
    actual = capture("candidate")
    assert check(capture("base"), actual, [delta(actual)]) == ([], 1)


def test_wrong_hash_fails_and_reports_observed_hash():
    actual = capture("candidate")
    failures, used = check(capture("base"), actual, [delta(actual, darwin="0" * 64)])
    assert used == 0 and harness.capture_digest(actual) in failures[0]


def test_stale_delta_fails_even_if_its_hash_matches():
    actual = capture("base")
    failures, used = check(actual, actual, [delta(actual)])
    assert used == 0 and "stale delta" in failures[0]


def test_missing_platform_fails_and_prints_hash():
    actual = capture("candidate")
    failures, used = check(capture("base"), actual, [delta(actual, linux="0" * 64)])
    assert used == 0 and "missing darwin" in failures[0]
    assert harness.capture_digest(actual) in failures[0]


def test_missing_platform_still_prints_hash_when_delta_is_stale():
    actual = capture("base")
    failures, used = check(actual, actual, [delta(actual, linux="0" * 64)])
    assert used == 0 and "stale delta" in failures[0]
    assert harness.capture_digest(actual) in failures[0]


@pytest.mark.parametrize("field", ["exit", "stdout", "stderr", "files"])
def test_mutant_changing_only_a_declared_case_is_caught(field):
    approved = capture("candidate")
    mutant = copy.deepcopy(approved)
    mutant[field] = {"artifact": "AA=="} if field == "files" else 1 if field == "exit" else "AA=="
    failures, used = check(capture("base"), mutant, [delta(approved)])
    assert used == 0 and "hash mismatch" in failures[0]


def test_declaration_schema_rejects_unknown_and_duplicate_cases(tmp_path):
    path = tmp_path / "deltas.json"
    row = delta(capture("candidate"))
    path.write_text(json.dumps([row, row]))
    with pytest.raises(ValueError, match="duplicate"):
        harness.load_deltas(path, ["example"])
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError, match="unknown"):
        harness.load_deltas(path, ["other"])


def test_record_updates_only_current_platform_and_keeps_other_hash(tmp_path):
    path = tmp_path / "deltas.json"
    actual = capture("candidate")
    path.write_text(json.dumps([delta(actual, linux="a" * 64)]))
    harness.record_delta(path, ["example"], "example", "reason", "golems#1", actual, "darwin")
    row = json.loads(path.read_text())[0]
    assert row["candidate_sha256"] == {"linux": "a" * 64, "darwin": harness.capture_digest(actual)}
    assert row["reason"] == "reason" and row["authority"] == "golems#1"


def test_base_and_candidate_execute_in_distinct_real_children(tmp_path):
    base = tmp_path / "base"
    harness.make_base(base)
    case = {"id": "parser-test", "target": "parser", "input": "echo ready"}
    with patch.object(harness.subprocess, "run", wraps=subprocess.run) as run:
        baseline = harness.capture(case, base, tmp_path)
        actual = harness.capture(case, ROOT, tmp_path)
    calls = run.call_args_list
    assert len(calls) == 2
    assert calls[0].args[0][-1] == str(base)
    assert calls[1].args[0][-1] == str(ROOT)
    assert baseline == actual and baseline["exit"] == 0


def test_candidate_mutation_uses_disposable_copy(tmp_path):
    candidate = tmp_path / "checkout"
    source = candidate / "skills/golem-powers/_shared/shell_parse.py"
    source.parent.mkdir(parents=True)
    source.write_text("original\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    mutation_tree = harness.copy_candidate_for_mutation(candidate, scratch / "candidate")
    (mutation_tree / source.relative_to(candidate)).write_text("interrupted mutant\n")

    assert source.read_text() == "original\n"
    assert (mutation_tree / source.relative_to(candidate)).read_text() == "interrupted mutant\n"


def test_record_cli_requires_case_reason_and_authority():
    proc = subprocess.run(["python3", str(ROOT / "scripts/ci/pristine-harness.py"), "record-delta"], capture_output=True)
    assert proc.returncode != 0
    assert b"--case" in proc.stderr and b"--reason" in proc.stderr and b"--authority" in proc.stderr

@pytest.mark.parametrize("raw", [
    '[{"case":"other","case":"example","reason":"r","authority":"a","candidate_sha256":{"darwin":"' + 'a' * 64 + '"}}]',
    '[{"case":"example","reason":"r","authority":"a","candidate_sha256":{"darwin":"' + 'b' * 64 + '","darwin":"' + 'a' * 64 + '"}}]',
])
def test_duplicate_json_keys_are_rejected(tmp_path, raw):
    path = tmp_path / "deltas.json"
    path.write_text(raw)
    with pytest.raises(ValueError, match="duplicate JSON key"):
        harness.load_deltas(path, ["example", "other"])


@pytest.mark.parametrize("change", ["extra", "missing-reason", "missing-authority"])
def test_schema_requires_exact_keys(tmp_path, change):
    row = delta(capture("candidate"))
    if change == "extra":
        row["extra"] = "ignored"
    else:
        del row[change.removeprefix("missing-")]
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError, match="delta requires"):
        harness.load_deltas(path, ["example"])


@pytest.mark.parametrize("key", ["reason", "authority"])
@pytest.mark.parametrize("value", ["", " \n\t", None, 7])
def test_schema_rejects_invalid_metadata(tmp_path, key, value):
    row = delta(capture("candidate"))
    row[key] = value
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError, match="nonempty strings"):
        harness.load_deltas(path, ["example"])


@pytest.mark.parametrize("hashes", [
    {"windows": "a" * 64}, {"*": "a" * 64}, {"darwin": "A" * 64},
    {"linux": "a" * 63}, {"darwin": "a" * 64 + "\n"}, {"darwin": None}, [],
])
def test_schema_rejects_invalid_platform_hashes(tmp_path, hashes):
    row = delta(capture("candidate"))
    row["candidate_sha256"] = hashes
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError, match="invalid platform hashes"):
        harness.load_deltas(path, ["example"])


@pytest.mark.parametrize("rows", [{}, {"example": {}}, "", None, 1])
def test_schema_rejects_non_list_top_level(tmp_path, rows):
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="deltas must be a list"):
        harness.load_deltas(path, ["example"])


@pytest.mark.parametrize("options", [[], ["--reason", "r"], ["--authority", "a"]])
def test_record_cli_rejects_case_without_both_metadata_options(options, tmp_path, capsys):
    # Missing options must fail before corpus validation or fixture creation.
    corpus = tmp_path / "invalid-corpus.json"
    corpus.write_text('[{"id":"example","target":"invalid"}]')
    with patch.object(harness, "CORPUS", corpus), patch.object(harness.sys, "argv", [
        "pristine-harness.py", "record-delta", "--case", "unknown", *options,
    ]):
        with pytest.raises(SystemExit) as error:
            harness.main()
    assert error.value.code == 2
    assert "record-delta requires --case, --reason and --authority" in capsys.readouterr().err


def test_record_cli_stale_case_refuses_to_write(tmp_path):
    from argparse import ArgumentParser, Namespace
    path = tmp_path / harness.DELTA_PATH
    path.parent.mkdir(parents=True)
    path.write_text("[]\n")
    args = Namespace(action="record-delta", case="example", reason="r", authority="golems#1", candidate_root=tmp_path)
    with patch.object(harness, "make_base"), patch.object(harness, "execute", return_value={"example": capture("base")}):
        with pytest.raises(SystemExit) as error:
            harness.run_locked(args, ArgumentParser(), [{"id": "example", "target": "parser"}], tmp_path)
    assert error.value.code == 2
    assert path.read_text() == "[]\n"


def test_used_delta_prints_case_reason_and_authority(capsys):
    actual = capture("candidate")
    row = delta(actual)
    assert check(capture("base"), actual, [row]) == ([], 1)
    output = capsys.readouterr().out
    assert "PRISTINE DELTA USED" in output
    assert all(json.dumps(row[key]) in output for key in ("case", "reason", "authority"))


@pytest.mark.parametrize("candidate_exit", [0, 1, 127])
def test_hook_deny_to_allow_requires_and_prints_lead_ruling(candidate_exit, capsys):
    base, actual = capture("base"), capture("candidate")
    base["exit"], actual["exit"] = 2, candidate_exit
    row = delta(actual)
    failures, used = harness.compare_captures({"example": base}, {"example": actual}, [row], "darwin", hook_cases={"example"})
    assert used == 0 and "deny→allow" in failures[0]
    assert "PRISTINE DELTA DENY→ALLOW" in capsys.readouterr().out
    row["allow_deny_to_allow"] = "golems#1"
    assert harness.compare_captures({"example": base}, {"example": actual}, [row], "darwin", hook_cases={"example"}) == ([], 1)
    assert row["allow_deny_to_allow"] in capsys.readouterr().out
    # Non-hook exits and hook deny→deny changes do not need this exception.
    assert check(base, actual, [delta(actual)]) == ([], 1)
    actual["exit"] = 2
    assert harness.compare_captures({"example": base}, {"example": actual}, [delta(actual)], "darwin", hook_cases={"example"}) == ([], 1)


@pytest.mark.parametrize("ruling", ["", " \t", None, 1])
def test_schema_rejects_empty_or_non_string_deny_to_allow_ruling(tmp_path, ruling):
    row = delta(capture("candidate"))
    row["allow_deny_to_allow"] = ruling
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError, match="lead ruling"):
        harness.load_deltas(path, ["example"])


def test_schema_accepts_explicit_deny_to_allow_ruling(tmp_path):
    row = delta(capture("candidate"))
    row["allow_deny_to_allow"] = "golems#1"
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    assert harness.load_deltas(path, ["example"]) == [row]


@pytest.mark.parametrize("target", ["tmp-block", "git-guardian"])
def test_check_wires_hook_targets_into_deny_to_allow_gate(tmp_path, target, capsys):
    from argparse import ArgumentParser, Namespace
    base, actual = capture("base"), capture("candidate")
    base["exit"] = 2
    goldens = tmp_path / "goldens.json"
    goldens.write_text(json.dumps({"base": harness.BASE, "results": {"example": base}}))
    path = tmp_path / harness.DELTA_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([delta(actual, **{harness.sys.platform: harness.capture_digest(actual)})]))
    args = Namespace(action="check", candidate_root=tmp_path)
    with patch.object(harness, "GOLDENS", goldens), patch.object(harness, "make_base"), \
         patch.object(harness, "validate_baseline"), \
         patch.object(harness, "execute", side_effect=[{"example": base}, {"example": actual}]):
        assert harness.run_locked(args, ArgumentParser(), [{"id": "example", "target": target}], tmp_path) == 1
    output = capsys.readouterr()
    assert "PRISTINE DECLARED DELTAS USED 0" in output.out
    assert "deny→allow requires" in output.err


def test_deny_to_allow_ruling_does_not_bypass_exact_hash():
    base, actual = capture("base"), capture("candidate")
    base["exit"] = 2
    row = delta(actual, darwin="0" * 64)
    row["allow_deny_to_allow"] = "golems#1"
    failures, used = harness.compare_captures({"example": base}, {"example": actual}, [row], "darwin", hook_cases={"example"})
    assert used == 0 and "hash mismatch" in failures[0]


@pytest.mark.parametrize("key", ["reason", "authority", "allow_deny_to_allow"])
@pytest.mark.parametrize("value", ["\u200b", "\u2060\ufeff", "x", "TBD", "ToDo", "n/a", "none", "-", " \t "])
def test_metadata_rejects_invisible_and_placeholder_values(tmp_path, key, value):
    row = delta(capture("candidate"))
    row[key] = value
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    with pytest.raises(ValueError):
        harness.load_deltas(path, ["example"])


@pytest.mark.parametrize("reference", [
    "golems#412", "https://github.com/EtanHey/golems/issues/412",
    "https://github.com/EtanHey/golems/pull/415#issuecomment-123",
    "collab:2026-09-30:lead-ruling-412",
])
def test_concrete_ruling_and_authority_references_are_accepted(tmp_path, reference):
    row = delta(capture("candidate"))
    row.update(authority=reference, allow_deny_to_allow=reference)
    path = tmp_path / "deltas.json"
    path.write_text(json.dumps([row]))
    assert harness.load_deltas(path, ["example"]) == [row]


@pytest.mark.parametrize("key", ["authority", "allow_deny_to_allow"])
@pytest.mark.parametrize("value", ["lead ruling", "golems#", "https://example.com/issues/412", "collab:2026-09-30:short"])
def test_reference_shape_is_required(tmp_path, key, value):
    row = delta(capture("candidate")); row[key] = value
    path = tmp_path / "deltas.json"; path.write_text(json.dumps([row]))
    with pytest.raises(ValueError): harness.load_deltas(path, ["example"])


def test_nfkc_format_and_whitespace_normalization(tmp_path):
    row = delta(capture("candidate"))
    row.update(reason="  Ｒｅｖｉｅｗｅｄ\u200b change ", authority=" ｇｏｌｅｍｓ＃４１２\u2060 ", allow_deny_to_allow=" golems #412\ufeff ")
    path = tmp_path / "deltas.json"; path.write_text(json.dumps([row]))
    loaded = harness.load_deltas(path, ["example"])[0]
    assert loaded["reason"] == "Reviewed change"
    assert loaded["authority"] == loaded["allow_deny_to_allow"] == "golems#412"


def test_hook_deny_remains_deny_and_nonblocking_error_to_zero_is_not_a_deny_change():
    base = capture("same"); base["exit"] = 2
    actual = copy.deepcopy(base); actual["stderr"] = "AA=="
    assert harness.compare_captures({"example":base},{"example":actual},[delta(actual)],"darwin",hook_cases={"example"}) == ([],1)
    base["exit"],actual["exit"] = 1,0
    assert harness.compare_captures({"example":base},{"example":actual},[delta(actual)],"darwin",hook_cases={"example"}) == ([],1)


@pytest.mark.parametrize("key", ["reason", "authority"])
def test_record_delta_rejects_invalid_metadata_without_writing(tmp_path, key):
    path = tmp_path / "deltas.json"; path.write_text("[]\n")
    metadata={"reason":"reviewedchange","authority":"golems#412"}; metadata[key]="\u200b"
    with pytest.raises(ValueError):
        harness.record_delta(path,["example"],"example",metadata["reason"],metadata["authority"],capture("candidate"),"darwin")
    assert path.read_text() == "[]\n"


def test_record_preserves_readable_reason_and_existing_declarations(tmp_path):
    path = tmp_path / "deltas.json"
    actual = capture("candidate")
    row = delta(actual, linux="a" * 64)
    row["reason"] = "Existing reviewed reason"
    path.write_text(json.dumps([row]))
    harness.record_delta(path, ["example", "second"], "second",
                         "  Protected root removal\tretains its reason.  ",
                         "golems#501", actual, "darwin")
    rows = {item["case"]: item for item in json.loads(path.read_text())}
    assert rows["example"]["reason"] == "Existing reviewed reason"
    assert rows["second"]["reason"] == "Protected root removal retains its reason."


def test_gemini_installed_profile_case_reaches_worker_cli(tmp_path):
    import base64
    cases = json.loads(harness.CORPUS.read_text())
    case = next(row for row in cases if row["id"] == "pr671-worker-installed-shell-profile")
    case = copy.deepcopy(case)
    case["args"].append("Run the scoped task")
    result = harness.capture(case, ROOT, tmp_path)
    assert result["exit"] == 0
    output = base64.b64decode(result["stdout"])
    assert b"AGY_ARG=--agent\nAGY_ARG=shell-worker\n" in output
    assert b"AGY_ARG=Run the scoped task\n" in output
    assert b"AGY_ARG=Gemini 3.8 Flash (High)\n" in output
    config = json.loads(base64.b64decode(result["files"]["project/.agents/mcp_config.json"]))
    assert {"fixture", "repo"} <= config["mcpServers"].keys()


@pytest.mark.parametrize("case_id", [
    "topup-guardian-cwd-worktree",
    "topup-guardian-cwd-nested-worktree",
    "topup-r2-guardian-find-clean",
    "topup-r2-api-find-clean",
    "topup-r2-guardian-sudo-force-push",
    "topup-r2-api-sudo-force-push",
])
def test_guardian_preserves_pristine_policy_in_incomplete_worktree(case_id, tmp_path):
    """Git builtin metadata must not reinterpret unrelated policy at startup."""
    corpus = json.loads(harness.CORPUS.read_text())
    case = next(row for row in corpus if row["id"] == case_id)
    harness.make_fixture(tmp_path)
    actual = harness.capture(case, ROOT, tmp_path)
    expected = harness.expected_on_host(json.loads(harness.GOLDENS.read_text()))
    declarations = harness.load_deltas(ROOT / harness.DELTA_PATH, [row["id"] for row in corpus])
    failures, _used = harness.compare_captures(
        {case_id: expected[case_id]}, {case_id: actual}, declarations, sys.platform,
        hook_cases={case_id} if case["target"] == "git-guardian" else set(),
    )
    assert failures == []
