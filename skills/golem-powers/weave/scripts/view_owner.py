"""Classify a complete, sanitized view_pack source before packing.

Run python3 view_owner.py events.json synthetic-map.json. Each event needs
turn_id (nonempty string), role and provenance {actor, delivery}. Use unknown
or omit either provenance component when evidence is missing. Direct owner
attribution requires positive evidence from the upstream producer. Neither a
user role nor text similarity proves authorship.

For owner input, direct certifies entirely authored text. Split typed and
pasted or quoted blocks into separate direct and pasted events with the
same turn_id. Use mixed when the producer cannot separate them. Mixed rows
are uncertain. The classifier cannot detect an unlabelled paste in prose.

The synthetic-markers-v1 object has a rules array of {literal, class, polarity}.
Only owner rows contribute matches. The owner-rows-v2 report groups overlapping
matches by class and polarity without offsets or word order. Refs are SHA-256 digests of
canonical JSON labels for joining within a stream. They are not anonymization.
No implicit files, root discovery, native session parsing or text output.
"""
from collections import Counter
import hashlib
from pathlib import Path
import sys
import unicodedata

import view_pack as pack


INDIRECT = ("relay", "inherited", "synthetic", "pasted")
ORIGINS = ("owner", "agent_user", "echo", *INDIRECT, "uncertain", "other")
CLASSES = ("slang", "language_switch", "transcription", "emphasis", "repetition",
           "praise", "correction", "reask", "confusion", "repair")
POLARITIES = ("positive", "negative", "neutral", "uncertain")


def digest(value):
    return hashlib.sha256(pack.encode(value)).hexdigest()


def normalize(text):
    return unicodedata.normalize("NFC", text.casefold())


def marker_rules(mapping):
    if (not isinstance(mapping, dict) or set(mapping) != {"schema", "rules"}
            or mapping["schema"] != "synthetic-markers-v1" or not isinstance(mapping["rules"], list)):
        raise ValueError
    seen = set()
    for rule in mapping["rules"]:
        if (not isinstance(rule, dict) or set(rule) != {"literal", "class", "polarity"}
                or not pack.label(rule["literal"]) or rule["class"] not in CLASSES
                or rule["polarity"] not in POLARITIES):
            raise ValueError
        key = (normalize(rule["literal"]), rule["class"])
        if key in seen:
            raise ValueError
        seen.add(key)
        yield key[0], key[1], rule["polarity"]


def matches(text, rules):
    body = normalize(text)
    counts = Counter()
    for needle, category, polarity in rules:
        start = body.find(needle)
        while start >= 0:
            counts[category, polarity] += 1
            start = body.find(needle, start + 1)
    # First-seen order would still disclose the sequence of matches.
    return [{"class": category, "polarity": polarity, "count": count}
            for (category, polarity), count in sorted(counts.items())]


def evidence(value, allowed):
    if not pack.label(value):
        raise ValueError
    return value if value in allowed else "unknown"


def origin(kind, role, actor, delivery):
    # A validated backward link identifies an echo even if its author was the owner.
    if kind == "echo":
        return "echo"
    if delivery in INDIRECT:
        return delivery
    if delivery != "direct":
        return "uncertain"
    if (role, actor) in (("assistant", "agent"), ("tool", "tool"), ("system", "system")):
        return "other"
    if role == "user" and kind in ("ask", "correction", "revision"):
        if actor == "owner":
            return "owner"
        if actor == "agent":
            return "agent_user"
    return "uncertain"


def _classify(source, mapping):
    header, events = pack.expected(source)
    rules = list(marker_rules(mapping))
    report = {
        "schema": "owner-rows-v2",
        "stream_ref": digest(header["stream"]),
        "revision_ref": digest(header["revision"]),
        "map_version": digest(mapping),
        "origins": dict.fromkeys(ORIGINS, 0),
        "classes": dict.fromkeys(CLASSES, 0),
        "polarities": dict.fromkeys(POLARITIES, 0),
        "rows": [],
    }
    for event in events.values():
        provenance = event["provenance"]
        if (not pack.label(event["turn_id"]) or not isinstance(provenance, dict)
                or set(provenance) - {"actor", "delivery"}):
            raise ValueError
        role = evidence(event["role"], ("user", "assistant", "tool", "system"))
        actor = evidence(provenance.get("actor", "unknown"), ("owner", "agent", "tool", "system"))
        delivery = evidence(provenance.get("delivery", "unknown"), ("direct", "mixed", *INDIRECT))
        category = origin(event["kind"], role, actor, delivery)
        hits = matches(event["text"], rules) if category == "owner" else []
        row = {
            "row": event["row"], "event_ref": digest(event["id"]),
            "turn_ref": digest(event["turn_id"]), "kind": event["kind"],
            "role": role, "actor": actor, "delivery": delivery,
            "origin": category, "uncertain": category == "uncertain", "markers": hits,
        }
        if category == "echo":
            row["echo_of"] = digest(event["echo_of"])
        report["rows"].append(row)
        report["origins"][category] += 1
        for hit in hits:
            report["classes"][hit["class"]] += hit["count"]
            report["polarities"][hit["polarity"]] += hit["count"]
    return report


def classify(source, mapping):
    """Return a text-free report, or reject the complete input without partial rows."""
    try:
        return _classify(source, mapping)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise ValueError("invalid owner input") from None


def main(args):
    try:
        source, mapping = args
        result = classify(pack.read(Path(source)), pack.read(Path(mapping)))
        encoded = pack.encode(result)
    except (OSError, ValueError, RecursionError, OverflowError):
        # JSON errors, invalid links and even filenames can contain input text.
        print("invalid owner input", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(encoded + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
