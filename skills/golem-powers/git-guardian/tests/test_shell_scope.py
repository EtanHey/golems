"""Check case detection on the scanner's real segment representation."""
from pathlib import Path
from runpy import run_path

case_start = run_path(str(Path(__file__).resolve().parents[1]
                          / "git_safety_impl" / "shell_scope.py"))["case_start"]


def test_repeated_case_arguments_scan_linearly():
    def checks(size):
        count = 0

        class Words(list):
            def __contains__(self, word):
                nonlocal count
                count += 1
                return super().__contains__(word)

        segments = [(Words(["echo", "case"]), None, ";") for _ in range(size)]
        assert case_start(segments) is None
        return count

    small, large = checks(100), checks(200)
    assert small <= 200 and large <= 2 * small, (small, large)


def test_first_case_with_later_end_wins():
    segments = [(["esac"], None, ";"), (["case"], ";", ";"),
                (["case"], ";", ";"), (["esac"], ";", None)]
    assert case_start(segments[:-1]) is None
    assert case_start(segments) == 1


def test_same_segment_counts_in_either_word_order():
    for words in (["case", "esac"], ["esac", "case"]):
        assert case_start([(words, None, None)]) == 0
