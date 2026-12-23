"""Use 6 of the Antigravity uses: Neon's throwaway proof of a speed-up.

It is the one use that may build, so its brief is read for the conditions in
/agent-routing, Antigravity section, use 6. The gate loads this file only for a
brief that speaks of a throwaway proof, so other dispatches do not pay for it.

A brief is read clause by clause (`clauses`): a "never" in one sentence does not
cover the next one. Naming the hard-rules file supplies every condition except
the model, the use line and the baseline. Contract: ../SKILL.md.
"""
import re

USE_LINE = "This is a throwaway proof of a speed-up (Antigravity use 6)."

NEG = (r"\b(?:never|not|no|none|nothing|nobody|nowhere|without|cannot|\w+n't|nor|neither|zero|avoid|forbid|forbidden|"
       r"banned|prohibited|refrain|off[- ]limits|out of bounds|free of)\b")
NEG_AFTER = (r"\W{0,3}(?:\w+\W+){0,3}?(?:forbidden|banned|prohibited|not allowed|not permitted|off[- ]limits|"
             r"out of bounds|never|none|nothing|zero)\b")


def negated(topic):
    return NEG + r".{0,120}?(?:" + topic + r")|(?:" + topic + r")" + NEG_AFTER


# "Stays local" and "never leaves this machine" rule out a push and a PR alike.
LOCAL = (r"\b(?:stays?|remains?|keep|kept|lives?)\b.{0,50}\blocal\b|\blocal[- ]only\b|\bpurely local\b|"
         r"\bonly (?:ever )?local(?:ly)?\b|" + NEG +
         r".{0,60}\bleaves? (?:this|the|your|that) (?:\w+ )?(?:mac|machine|computer|worktree|checkout)\b")
HELPER = (r"\b(?:helpers?|child(?:ren)?|sub-?agents?|delegat\w+|hand(?:ing)? (?:off|out|parts)|"
          r"other (?:models?|agents?))\b")
# "No secrets files" is hard rule 3; use 6 rules out a secret from any source.
SECRET = (r"\b(?:secrets?|credentials?|passwords?|api[- ]?keys?|(?:access|auth|api|bearer) tokens?|tokens?|logins?)\b"
          r"(?! files?\b)")
# A time or a rate. In a proof's brief one of these is the baseline unless its clause sets
# a goal or says nobody measured it; a size or a percentage needs the word "baseline".
NUMBER = (r"(?:\d[\d.,]*[ -]?(?:ms|µs|us|ns|s|secs?|seconds?|milliseconds?|microseconds?|mins?|minutes?|h|hours?|fps|qps|rps|"
          r"tps|[\w-]+ ?(?:per |/ ?)(?:s|sec|second|min|minute|hour))\b|"
          r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|sixty|ninety|"
          r"half an?|an?)(?: and a half)?[ -](?:milliseconds?|seconds?|minutes?|hours?)\b)")
NOT_MEASURED = (r"\b(?:no|without an?|missing) (?:\w+ )?baseline\b|\bguess\w*|\bestimat\w+|\bunknown\b|\btbd\b|"
                r"\b(?:not|never|\w+n't) (?:\w+ ){0,2}measured\b|\bbaseline\b.{0,20}\b(?:later|first)\b")
GOAL = (r"\b(?:goal|target|aim\w*|want|hope\w*|should|expect\w*|must|under|below|less than|at most|up to|within|limit|"
        r"timeout|budget|stop after)\b")
SURELY_MEASURED = r"\b(?:baseline|today|now|current(?:ly)?|measured)\b"
BASELINE_FILE = r"\bbaseline\b.{0,60}\b(?:is|are|was|were|sits?|in|at)\b.{0,30}[\w/-]+\.\w{2,5}\b"
SAME = r"\b(?:same|identical(?:ly)?|unchanged|exact(?:ly)?)\b"
METHOD = (r"\b(?:way|commands?|scripts?|harness|methods?|bench\w*|measur\w*|tim(?:ed|er|ing)|loops?|runs?|workload|"
          r"quer(?:y|ies)|inputs?|setup|steps|procedure)\b")
INVENTED = (r"\b(?:invent(?:ed)?|made[- ]up|make up|synthetic|fake|mock(?:ed)?|dummy|fabricated|fictional|fictitious|"
            r"artificial|randomly generated|generated? (?:\w+ )?(?:rows|data|records|input|text|documents?|files?|jobs|events)|"
            r"random(?:ly generated)? (?:rows|data|records|numbers|input|text))\b")
REPORTING = (r"\b(?:report|send|return|reply|come back|tell me|finish|hand back|give me|final message|at the end|"
             r"done|deliver|write[- ]?up|answer|include|end with)\b")
REPORT_PARTS = (
    r"\b(?:diff|patch)\b|\bcode\b.{0,25}\bas text\b",
    r"\b(?:left out|leaves? out|leaving out|skipped|omitted|omissions?|missing|excluded|simplified|gaps?|"
    r"did not|didn't|does not|doesn't|not (?:\w+ )?(?:covered|cover|done|included?|handled?|built))\b",
    r"\bhow\b.{0,50}\b(?:measur\w+|timed|got|get|taken|took|tested|obtained)\b|"
    r"\b(?:methods?|commands?|way|procedure)\b",
    r"\b(?:baseline|before|old|both|original)\b",
    r"\b(?:numbers?|results?|figures?|times|timings?|after|new|gain)\b",
)

# (key, what is missing, the words that satisfy it), in the order they are reported.
CONDITIONS = (
    ("model", "a Neon model on the dispatch (of the Gemini models, only Neon does this)", "model: gemini-4-neon"),
    ("use", "a line that says it is a throwaway proof of a speed-up", USE_LINE),
    ("baseline", "the measured baseline with its number", "Baseline, measured today: 840 ms."),
    ("same", "measuring the proof the same way as the baseline", "Measure the proof the same way as the baseline."),
    ("worktree", "writing only in its own worktree", "Write only inside your own worktree."),
    ("push", "a branch that is never pushed", "Never push the branch."),
    ("pr", "never opening a PR", "Never open a PR."),
    ("install", "no installs of any kind", "No installs of any kind."),
    ("app", "no app changes", "No app changes."),
    ("data", "invented data only", "Invented data only, no real records."),
    ("secret", "no secret from any source", "Use no secret from any source."),
    ("helpers", "the rule for cheaper helpers", "Do all the work yourself, with no helpers."),
    ("report", "the whole report", "Report the baseline, the proof's number, how it was measured, what was left out, "
     "and the diff as text."),
)

# What the rule forbids, by the condition it breaks. ORDERS count at the start of a
# clause (an order to the child); COMMANDS count anywhere in one.
ORDER_START = r"(?:^|\band\s+|[,:]\s*)(?:please\s+|finally,?\s+|you (?:may|can|should|must)\s+)?"
ORDERS = (
    ("push", r"push\b(?! nothing).{0,30}\b(?:branch|commits?|code|work|changes|it|origin|github|remote)\b"),
    ("pr", r"(?:open|create|raise|submit|file|make) (?:an? |the )?(?:\w+ )?(?:PR|pull request)\b"),
    ("install", r"install (?!nothing\b|no\b)\w+"),
    # Rows "like" the real ones, or the "shape" of a live table, are still invented data.
    ("data", r"(?:copy|export|sample|dump|pull|use|load|take|query|read) (?:(?!\b(?:like|shape|schema|structure)\b).){0,50}\b(?:real|production|prod|live|development|"
             r"dev|customer)(?: \w+)? (?:records?|rows?|data|database|db|store|dump|tables?)\b"),
    ("secret", r"(?:read|use|take|get|load|fetch|copy) .{0,40}\b(?:api[- ]?keys?|secrets?|credentials?|passwords?|"
               r"(?:access|auth|api|bearer) tokens?)\b"),
    ("helpers", r"(?:hand|give|delegate|spawn|start) .{0,60}\b(?:gemini|argon)\b"),
)
COMMANDS = (
    ("push", r"\bgit push\b"),
    ("pr", r"\bgh pr create\b"),
    # A package runner fetches a missing package, unless told not to.
    ("install", r"\b(?:npx|bunx)\s+(?!(?:-\S+\s+)*--no(?:-install)?\s)(?:-\S+\s+)*(?:next|vite)\s+build\b|"
                r"\b(?:pnpm|yarn)\s+dlx\b|\bxcodebuild\b.{0,200}\binstall\b"),
    ("app", r"/Applications\b|\blaunchctl\b"),
    ("worktree", r"\brm\s+(?:-\w+\s+)*-\w*[rR]"),
)
OTHER_ACTOR = r"\b(?:lead|builder|codex|claude|reviewer|real build|will|later)\b"

THROWAWAY = (r"\bthrow(?:n|ing)?[- ]?(?:it )?(?:away|out)\b|\b(?:nobody|no one|never) (?:\w+ ){0,2}merges?\b|\bdisposable\b|\bdiscard\w*|\b(?:never|not|nothing) (?:\w+ ){0,3}merged\b|"
             r"\bnever merge\b|\bdeleted? (?:it )?after|\bbinned\b|\bscrap(?:ped)?\b")
PROOF = r"\b(?:proofs?|prove|prototypes?|spikes?|experiments?|poc|trial|demo)\b"
SPEED = (r"\b(?:speed\w*|fast\w*|quick\w*|latency|slow\w*|performance|perf|seconds|gains?|time)\b|\d ?m?s\b")
STATED = (r"^(?:this is|you are building|your (?:task|job)\b.{0,20}?|task:|goal:|please)?\s*(?:to )?"
          r"(?:build|make|write|create|prototype)?(?: and test)? ?(?:an?|one|the) (?:\w+ ){0,2}"
          r"(?:throw[- ]?away|disposable) (?:\w+ ){0,2}(?:proof|prototype|spike|poc|experiment)\b")
READ_ONLY_USE = (r"\b(?:writes?|changes?) (?:nothing|no files)\b|\bread[- ]only\b|\bnarrat\w+|"
                 r"\bdesign (?:help|review)\b")

LIST_ITEM = re.compile(r"\s*(?:[-+*•]|\d+[.)])\s+")
CLAUSE_END = re.compile(r"(?<=[.!?;])\s+|,?\s+(?:and )?(?:then|but|however|afterwards)\s+")


def has(pattern, text):
    return re.search(pattern, text, re.IGNORECASE) is not None


def own_lines(sources, hard_rules):
    """The sources without the hard-rules file's own lines: what this brief itself says."""
    canonical = {line.strip() for line in hard_rules.splitlines() if line.strip()}
    return ["\n".join(line for line in source.splitlines() if line.strip() not in canonical) for source in sources]


def clauses(text):
    """(introducing line, clause) pairs of `text`, with wrapped lines joined and emphasis
    dropped. A list item carries the line that opens its list, so "Never:" covers "- push
    the branch"; "don't forget to push" reads as "push"."""
    text = text.replace("\u2019", "'")
    out, intro, lead, body = [], "", "", []

    def flush():
        joined = re.sub(r"[*`]", "", " ".join(body))
        joined = re.sub(r"\b(?:do not|don't|never) (?:forget|hesitate|fail) to\s+", "", joined, flags=re.IGNORECASE)
        out.extend((lead, piece.strip(" ,;")) for piece in CLAUSE_END.split(joined) if piece.strip(" ,;"))
        body.clear()

    for line in text.splitlines():
        bare = line.strip()
        item = LIST_ITEM.match(line)
        if not bare:
            flush()
        elif item:
            flush()
            lead = intro
            body.append(line[item.end():].strip())
        elif bare[0] in "#|$>":
            flush()
            lead = ""
            body.append(bare.strip("#|$> "))
            flush()
            intro = bare.strip("# ") if bare[0] == "#" else ""
        else:
            if not body:
                lead = ""
            body.append(bare)
            if not line[0].isspace():
                intro = ""
            if bare.rstrip("*_").endswith(":"):
                intro = re.sub(r"[*`]", "", bare)
                flush()
    flush()
    return out


def declares(text):
    """The words amount to "a throwaway proof of a speed-up", wherever they stand."""
    return (all(has(p, text) for p in (THROWAWAY, PROOF, SPEED))
            and not has(r"\b(?:not|isn't) an? (?:throw[- ]?away|disposable)", text))


def states(own):
    """The brief hands the child a throwaway proof in so many words. This is the test when
    nothing in it builds, so a review, narration or design brief that only mentions a
    proof is left as it was."""
    text = " ".join(body for _, body in own)
    return declares(text) and not has(READ_ONLY_USE, text) and any(has(STATED, body) for _, body in own)


def applies(sources, hard_rules, builds):
    """Whether this is a use 6 brief: declared loosely when it builds, plainly when it doesn't."""
    own = own_lines(sources, hard_rules)
    return declares("\n".join(own)) if builds else states([c for source in own for c in clauses(source)])


def broken_order(own):
    """(condition key, the order) of the first clause that orders what the rule forbids. A
    negation before it, or another actor ("the lead will ..."), clears it."""
    for lead, body in own:
        for table, start in ((ORDERS, ORDER_START), (COMMANDS, "")):
            for key, order in table:
                match = re.search(start + "(" + order + ")", body, re.IGNORECASE)
                if match and not has(NEG, f"{lead} {body[:match.end()]}") \
                        and not re.match(NEG_AFTER, body[match.end():], re.IGNORECASE) \
                        and not has(OTHER_ACTOR, body[:match.start(1)]):
                    return key, match.group(1)
    return None, ""


def has_baseline(own):
    for lead, body in own:
        clause = f"{lead} {body}"
        if has(NOT_MEASURED, clause):
            continue
        # "It needs 77 s, and the target is under 20 s": the goal covers only its own part.
        if has(NUMBER, body) and has(SURELY_MEASURED, clause) \
                or any(has(NUMBER, part) and not has(GOAL, f"{lead} {part}") for part in body.split(", ")):
            return True
        if has(r"\bbaseline\b", clause) and has(r"\d ?(?:%|x\b|[kmg]i?b\b)", body):
            return True
        if has(BASELINE_FILE, clause) and not has(r"\b(?:write|save|record|put|store)\b", clause):
            return True
    return False


def has_report(every):
    """All five parts of the report, within a few clauses of a word that asks for one."""
    for at, clause in enumerate(every):
        if has(REPORTING, clause):
            window = " ".join(every[at:at + 7])
            if all(has(part, window) for part in REPORT_PARTS):
                return True
    return False


def has_helper_rule(every):
    """No helpers at all, or helpers under the same rules and never another Gemini."""
    if any((has(NEG + r".{0,80}?" + HELPER, c) and not has("gemini", c)) or
           has(r"\b(?:do|build|write|work|all|everything|whole)\b.{0,50}\b(?:yourself|on your own|alone)\b", c)
           for c in every):
        return True
    return (any(has(HELPER, c) for c in every)
            and any(has(r"\b(?:same|these|those|identical|all)\b.{0,20}\b(?:rules|limits|conditions)\b", c) for c in every)
            and any(has(NEG + r".{0,80}?gemini|\bclaude\.subagent\.cheap\b|\bsmall codex\b", c) for c in every))


def missing(sources, hard_rules, model):
    """One message part for each condition of use 6 this proof does not meet; empty means it may go."""
    own = [c for source in own_lines(sources, hard_rules) for c in clauses(source)]
    met = {
        "model": isinstance(model, str) and "neon" in model.lower(),
        "use": declares("\n".join(body for _, body in own)),
        "baseline": has_baseline(own),
    }
    present = {line.strip() for source in sources for line in source.splitlines()}
    if all(line.strip() in present for line in hard_rules.splitlines()):
        met.update((key, True) for key, _, _ in CONDITIONS if key not in met)
    else:
        met.update(met_in_words([f"{lead} {body}" for source in sources for lead, body in clauses(source)]))
    broken, order = broken_order(own)
    parts = []
    for key, what, fix in CONDITIONS:
        if key == broken:
            parts.append(f"it orders \"{order[:60]}\", against {what}: drop that and write \"{fix}\"")
        elif not met[key]:
            parts.append(f"it lacks {what}: {'set' if key == 'model' else 'add'} \"{fix}\"")
    return parts


def met_in_words(every):
    """Which conditions of the hard-rules file a brief that does not carry the whole file states itself."""
    def says(pattern):
        return any(has(pattern, clause) for clause in every)

    return {
        "same": says(SAME + r".{0,60}" + METHOD + "|" + METHOD + r".{0,60}" + SAME +
                     r"|\b(?:my|the|this|that) (?:script|command|harness|bench\w*|loop|method)\b.{0,30}\b(?:too|again|as well)\b|"
                     r"\b(?:measure|time|repeat|rerun)\b.{0,60}\b(?:like|baseline|my (?:measurement|bench\w*|timing))\b|" +
                     NEG + r".{0,20}\bchange\b.{0,20}\b(?:script|command|harness|bench\w*|method)\b"),
        "worktree": says(r"\bwork[- ]?tree\b|\byour own (?:checkout|clone|copy)\b"),
        "push": says(negated(r"\bpush\w*|\bpublish\w*|\bgithub\b|\bremote\b") + r"|\bunpushed\b|" + LOCAL),
        "pr": says(negated(r"\bPRs?\b|\bpull[- ]requests?\b") + "|" + LOCAL),
        "install": says(negated(r"\binstall\w*|\bpackages?\b|\bdependenc\w+|\bdownload\w*") +
                        r"|\b(?:only|with|using|stick to)\b.{0,40}\balready\b.{0,30}\b(?:installed|there|here|available|present|machine|mac)\b"),
        "app": says(negated(r"\bapps?\b|\bapplications?\b") + "|" + NEG + r".{0,40}\b(?:outside|else on)\b"
                    r"|\bapps?\b.{0,20}\b(?:alone|as it|as they|untouched|unchanged)\b|\bhands off\b.{0,30}\bapps?\b"),
        "data": says(INVENTED + "|" + NEG + r".{0,80}?\b(?:real|actual) (?:\w+ )?(?:data|records?|rows?|users?|customers?)\b"),
        "secret": says(negated(SECRET)),
        "helpers": has_helper_rule(every),
        "report": has_report(every),
    }
