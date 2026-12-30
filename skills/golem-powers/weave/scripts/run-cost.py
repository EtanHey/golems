#!/usr/bin/env python3
"""Measure one offline accounting projection. See references/run-cost.md."""
import json
import sys
from decimal import Decimal, ROUND_CEILING, localcontext
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def count(value):
    require(type(value) is int and value >= 0)
    return value


def totals(rows, field):
    require(type(rows) is list and rows)
    seen = set()
    result = dict(input_tokens=0, output_tokens=0, micro_usd=0)
    units = retries = 0
    for row in rows:
        require(set(row) <= {*result, "unit", field, "retries"})
        unit = count(row["unit"])
        require(unit not in seen)
        seen.add(unit)
        units += count(row[field])
        prior = row.get("retries", [])
        require(type(prior) is list)
        require(all(set(item) == set(result) for item in prior))
        retries += len(prior)
        for attempt in [*prior, row]:
            for key in result:
                value = count(attempt[key])
                require(value > 0 or key == "output_tokens")
                result[key] += value
    return dict(result, units=len(seen), itemized_retries=retries, **{field: units})


def distinct_count(spans):
    """Each list groups one original chunk, across pieces and looks."""
    total = 0
    for group in spans:
        require(type(group) is list)
        kept = []
        for span in group:
            require(type(span) is list and len(span) == 2)
            start, end = map(count, span)
            require(start <= end)
            if not any(start <= right and left <= end for left, right in kept):
                kept.append((start, end))
        total += len(kept)
    return total


def measure(run, allowance):
    require(set(run) <= {"readers", "checkers", "complete", "checked",
                         "held_spans", "missing_attempts", "chunks"})
    read = totals(run["readers"], "finds")
    check = totals(run["checkers"], "checked")
    checked = count(run["checked"])
    chunks = count(run["chunks"])
    spans = run["held_spans"]
    require(type(spans) is list and len(spans) == chunks > 0)
    distinct = distinct_count(spans)
    held = sum(map(len, spans))
    require(all(row["unit"] < chunks and len(spans[row["unit"]]) <= row["finds"]
                for row in run["readers"]))
    missing = run["missing_attempts"]
    require(type(missing) is bool and type(run["complete"]) is bool)
    require(allowance is None or missing)
    complete = (run["complete"] and read["units"] == chunks
                and read["finds"] == checked == check["checked"] and held <= checked)
    tokens = sum(r["input_tokens"] + r["output_tokens"] for r in (read, check))
    micros = Decimal(read["micro_usd"] + check["micro_usd"])
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, micros.adjusted() + 1)
        dollars = micros / 1_000_000
    status = "ok"
    if not complete:
        status = "incomplete"
    elif not held:
        status = "zero_true"
    elif missing:
        status = "incomplete_attempts" if allowance is None else "bounded_incomplete"

    def rates(n):
        if status not in ("ok", "bounded_incomplete"):
            return None
        upper = None
        if allowance is not None:
            with localcontext() as ctx:
                # Include every accepted fractional place and a carry before dividing upward.
                ctx.prec = max(dollars.adjusted(), allowance.adjusted()) + 102
                ctx.rounding = ROUND_CEILING
                upper = format((dollars + allowance) / n, "f")
        return dict(observed_tokens=tokens / n, recorded_usd=format(dollars / n, "f"),
                    conditional_upper_usd=upper)

    return dict(status=status, chunks=chunks, reader=read, checker=check,
                checked=checked, held=held, distinct=distinct, missing_attempts=missing,
                observed_tokens=tokens, recorded_usd=format(dollars, "f"),
                allowance_usd=None if allowance is None else format(allowance, "f"),
                per_distinct=rates(distinct), per_held=rates(held))


def main():
    try:
        allowance = None
        if len(sys.argv) == 4 and sys.argv[2] == "--extra-usd":
            allowance = Decimal(sys.argv[3])
            require(allowance.is_finite() and allowance >= 0)
            # Bound both sides of the decimal point before fixed-point expansion.
            require(allowance.as_tuple().exponent >= -100 and allowance.adjusted() < 100)
        else:
            require(len(sys.argv) == 2)
        data = sys.stdin.read() if sys.argv[1] == "-" else Path(sys.argv[1]).read_text(encoding="utf-8")
        result = measure(json.loads(data, object_pairs_hook=unique), allowance)
        print(json.dumps(result, allow_nan=False))
        return 0 if result["status"] in ("ok", "bounded_incomplete") else 1
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        print("Invalid accounting input", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
