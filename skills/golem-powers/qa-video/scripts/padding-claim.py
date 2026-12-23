"""Decide whether a reader only described the empty cells of a short contact sheet.

dense-windows.sh always tiles 5x4, so a sheet with fewer than 20 frames ends in
black cells. A truthful reader may cite those cells by index. This judges the
words of the whole claim, not its grammar: the claim must say the cells are
empty, and every other word must be neutral. Any other word (button, dialog,
opens), quote or path fails closed, and the normal bounds rule applies.
"""
import re

SHEET_CELLS = 20
MAX_CLAIM = 400
# visual-batch.py leaves this where it removed a quote or path. It is whitespace
# to the citation parser and never neutral here.
REMOVED = '\x1f'
CITED = '\x00'  # Replaces each citation, at the same length.


def words(text):
    return frozenset(text.split())


EMPTY = words('''black blacked blank blanks empty unused unfilled unpopulated unoccupied vacant void padding padded filler
    absent missing''')
NEGATORS = words('no not never none nothing without lack lacks lacking')
# Denying one of these says a cell is empty ("no frames", "not used").
DENIED = words('''frame frames tile tiles content contents image images imagery picture pictures footage video clip
    recording screen used filled populated present applicable determined exist real actual valid visible corresponding
    matching associated captured extracted recorded sampled source available shown part anything data information
    detail details observation observations occupied needed correspond''')
NEUTRAL = words('''a an the this that these those they it its them i each all both every any other others rest remaining
    remainder last final trailing one ones two three four five six seven eight nine ten eleven twelve thirteen fourteen
    fifteen sixteen seventeen eighteen nineteen i to too also again still onward onwards dark dummy part is are was
    were be been being appear appears look looks seem seems remain remains stay stays show shows showing shown display
    displays contain contains containing have has having hold holds carry carries lie lies fall falls fill throughout
    do does just only merely simply entirely completely fully totally purely wholly solid plain pure uniform uniformly intentionally deliberately left leaving here there so thus hence therefore then as because since due to
    with of in on at for from by after past beyond and or but while whereas where which more further additional new out
    short visible filled tile tiles cell cells slot slots position positions space spaces areas square squares
    rectangle rectangles placeholders me meaning ignore ignored ignoring skipped disregarded excluded omitted''')
# A denial reaches to the next of these: "no frames, just black" is not "no black".
BREAKS = frozenset(',;:()=–—-') | words('and because since so while but whereas with leaving')

_SOURCE = r'(?:video|clip|recording|footage|window|cue|sequence|capture|sheet|frames?|tiles?|images?)'
_COUNT = (r'(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|'
          r'seventeen|eighteen|nineteen)')
_BLACK = r'(?:' + '|'.join(sorted(EMPTY)) + r')\b'
# Words that also name parts of an app (window, video, grid, bottom) are neutral
# only inside a phrase about the recording or the sheet.
PHRASES = [(re.compile(pattern), replacement) for pattern, replacement in (
    (r'\bnon-?existent\b', 'missing'),
    (r'\b(?:image|frame|video|picture) data\b', 'content'),
    (r'\bnot (?:a )?part of (?:the |this )?(?:' + _SOURCE + r'|grid)\b', 'missing'),
    (r'\bnothing (?:moves|moved|changes|changed|happens|happened)\b', 'nothing'),
    (r'\b(nothing|no \w+) (?:else |more )?(?:to|worth) (?:reporting|report|see|show|describe|describing|note|noting|read|'
     r'observe|display|analy[sz]e)\b', r'\1'),
    (r'\bi (?:can |could )?(?:see|saw|find|found|observe|observed)\b', ' '),
    (r'\b(?:can|could|may|should|must) (?:safely )?be (?=(?:ignored|skipped|disregarded|excluded|omitted)\b)', ' '),
    (r'\b(?:nothing|no (?:frames?|content|images?|tiles?)) (?:but|except(?: for)?|other than|besides)\b', 'only'),
    (r'\b(?:the |this )?(?:source )?' + _SOURCE + r' (?:has |had |have |is |are |was |were |just |already |only )*'
     r'(?:ends?|ended|ending|stops?|stopped|finish(?:es|ed)|over|short|shorter|ran out|runs out|run out|incomplete|'
     r'partial)\b', ' '),
    (r'\b(?:the |this )?(?:end|length|duration) of (?:the |this )?(?:contact |source )*(?:' + _SOURCE + r'|grid)\b', ' '),
    (r'\b(?:past|beyond|after|outside) (?:the )?(?:(?:last|final)(?: real| actual| valid| captured)? (?:frame|tile|'
     r'image)|video|clip|recording|footage|window|sequence|capture)\b', ' '),
    (r'\b(?:the |this )?sheet (?:only |just )*(?:has|have|contains|holds)\b', ' '),
    (r'\b(?:only |just )*(?:\d+|' + _COUNT + r') (?:real |actual |valid |captured )*(?:frames|tiles)\b(?: (?:were |are )?'
     r'(?:captured|extracted|sampled|recorded|available|exist|existed|shown|used)\b)?', ' '),
    (r'\b(?:bottom|lower|last|final|second|other|remaining) (?:half|part|portion|section) of (?=(?:the |this )?'
     r'(?:contact )?(?:grid|sheet)\b)', 'rest of '),
    (r'\b(?:in|on|of|for|from|within|inside) (?:the |this |a )?(?:contact |5x4 |short |partial )*(?:grid|sheet)\b', ' '),
    (r'\b(?:contact |5x4 )*(?:grid|sheet) (?=(?:cells|slots|positions|spaces|squares|tiles|padding)\b)', ' '),
    (r'\b(?:bottom|lower) (?=(?:cells|slots|positions|squares|tiles|\x00))', ' '),
    (r'\b(' + _BLACK + r'|plain|solid) (?:background|pixels)\b', r'\1'),
    # "no frames in the empty tiles": the denial does not cover "empty".
    (r'\b(frames?|content|images?|footage|data|shown|visible|nothing) (?:in|for|on) (?=(?:(?:the|these|those|all|'
     r'remaining) )*' + _BLACK + ')', r'\1, '),
    (r'\bi\.e\.', ', '),
    (r'\bas expected\b', ' '),
    (r'\b(?:the |this )?(?:grid|sheet) (?:is |was )?(?:only |just )*(?:half|partly|partially) (?:full|filled)\b', ' '),
    (r'\beverything (?:after|past|beyond) (?:it|that|this)\b', ' '),
    (r'\b\d{1,2}(?= (?:\w+ )?(?:cells|slots|positions|squares|rectangles|\x00))', ' '),
)]
_ROWS = re.compile(r'\b(?:(?:bottom|last|final|lower|remaining|other|whole|full|entire|one|two|three)\s+)+rows?\b|'
                   r'\brows? \d(?: ?(?:[-–,&]|and|to|through) ?\d)*(?!\d)')
_TOKEN = re.compile(r"\x00+|\x1f|[a-z]+(?:['’]t\b)?|\S")

_HOST = re.compile(  # "The cell in tile 12" is something inside the tile, not the tile.
    r'\b(?:grid|sheet|cell|slot|position|square|rectangle|part|rest|remainder|background|rows?)\s+'
    r'(?:in|on|at|of|inside|within)\s+\x00|\bthe (?:remaining |empty )?space (?:in|on|at|of|inside|within) \x00')
_REFERS = re.compile(  # "It is black in tile 12": the pronoun is whatever the reader named before.
    r'\b(?:its?|they|them|this|that|these|those|ones?|both|each|others?|all (?:is|are|was|were|of)|the (?:last|final|space|tile|frame|cell|slot|position|'
    r'square|rectangle))\b'
    r'[^;]*\b(?:in|on|at|by|inside|within)\s+(?:the\s+)?\x00|'
    r'^[^\w\x00]*(?:it|they|this|that|these|those|both|each)\b(?!\s*\x00)|'
    r'\b(?:in|on|at|by|inside|within)\s+(?:the\s+)?\x00+[\s,]*(?:its?|they|this|that|these|those|ones?|both|each|the)\b')
_GONE = re.compile(r'\b(?:missing|absent)\s+(?:in|on|at|from|by)\s+(?:the\s+)?\x00')
_SHOWS_ONE = re.compile(  # "Tile 12 shows a black rectangle" describes a thing inside it.
    r'\b(?:shows?|showing|contains?|containing|has|have|displays?|holds?)\b[^,;()]*\b(?:cell|slot|area|square|'
    r'rectangle|position)\b|\b(?:shows?|showing|contains?|containing|has|have|displays?|holds?) [^,;()]*\b(?:\d+|' + _COUNT
    + r') [^,;()]*\b(?:squares|rectangles|cells|areas|slots|positions|spaces)\b')
_SEVERAL = re.compile(r'\b(?:cells|slots|positions|squares|rectangles|placeholders|spaces|areas|rest|remainder)\b')

_SENTENCE = re.compile(r'[\n!]|(?<!\.)(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)\.(?![.\d]|[eg]\.)')
_SEPARATOR = re.compile(r'[;,()—]|\s[-–]\s|\b(?:and|while|whereas|but)\b', re.I)
_VERB = re.compile(r'\b(?:is|are|was|were|shows?|appears?|remains?|stays?|has|have|contains?)\b', re.I)
_AT_CITED = re.compile(r'\b(?:in|on|at|of|from|by|for|inside|within)\s+(?:the\s+)?\x00', re.I)
# A part with its own subject: "... and nothing is in tiles 10-19", "... and black cells in tiles 10-19".
# Not "the dialog shows text in tile 9, and nothing in tile 12", which is still about the dialog.
_NONE = r'(?:nothing|no\s+(?:\w+\s+)?(?:frames?|content|images?|footage))'
_CELLS = re.compile(r'\W*(?:and|while|whereas|but)?\s*(?:there\s+(?:is|are)\s+' + _NONE + '|' + _NONE + r'\s+(?:is|are)|'
                    r'(?:there\s+are\s+)?(?:only\s+)?(?:the\s+)?' + _BLACK
                    + r'\s+(?:cells|slots|positions|squares|padding|frames))\b', re.I)


def says_only_empty(claim, cited):
    """True when the claim says its cells are empty and says nothing else."""
    # A padding claim is short; a longer one fails closed and keeps this cheap.
    if any(lo < 0 or hi >= SHEET_CELLS for lo, hi in cited) or len(claim) > MAX_CLAIM:
        return False
    text = re.sub(r'[ \t\r]+', ' ', claim.lower())
    single = sum(hi - lo + 1 for lo, hi in cited) == 1
    if _ROWS.search(text):
        # Rows are the sheet's own only when the citation covers whole rows to its end.
        if min(lo for lo, _ in cited) % 5 or max(hi for _, hi in cited) != SHEET_CELLS - 1 or _AT_CITED.search(text):
            return False
        text = _ROWS.sub('cells', text)
    if _SHOWS_ONE.search(text):
        return False
    for pattern, replacement in PHRASES:
        text = pattern.sub(replacement, text)
    text = re.sub(' +', ' ', text)
    if any(inside.search(text) for inside in (_HOST, _REFERS)) or (single and _SEVERAL.search(text)):
        return False
    if _GONE.search(text) and not re.search(r'\b(?:frames?|content|images?|footage|data)\b', text):
        return False  # "Missing from tile 12" is about something else; "frames missing from tiles 10-19" is not.
    empty = denied = pending = False  # `pending`: a denial that has not reached its word yet.
    previous = ''
    for token in _TOKEN.findall(text):
        if token in BREAKS:
            denied = pending  # "not (at all) black" still denies "black".
        elif token[0] == CITED or token in '*_':
            continue
        elif token in NEGATORS or token.endswith(("'t", '’t')):
            if denied:
                return False
            denied, pending = True, token != 'nothing'
            empty = empty or token == 'nothing'
        elif token in EMPTY:
            if denied:  # "not blank"
                return False
            empty = True
        elif denied and token in DENIED:
            empty, pending = True, False
        elif token not in NEUTRAL and not (token in ('frame', 'frames') and previous in EMPTY):
            return False
        previous = token
    return empty and not pending


def _claims(text, start, end):
    """Split one sentence where both sides cite tiles; (start, end) per claim."""
    edges, left = [], start
    for separator in _SEPARATOR.finditer(text, start, end):
        before = text[left:separator.start()]
        # "the button in tile 9 and tile 12 is black" is one list, not two claims.
        if separator[0].lower() == 'and' and before.rstrip()[-1:] == CITED and not _VERB.search(before):
            continue
        edges.append((left, separator.start()))
        left = separator.start()
    edges.append((left, end))
    firsts, lefts, gap = [], [], None
    for left, right in edges:
        chunk = text[left:right]
        if CITED not in chunk:
            gap = left if gap is None else gap
            continue
        first = left
        if not firsts or (_AT_CITED.search(chunk) and not _CELLS.match(chunk)):
            first = start  # "red in tile 9, black in tile 12": the subject is further back.
        elif gap is not None and not any(word in EMPTY | NEGATORS for word in re.findall('[a-z]+', chunk.lower())):
            first = gap  # "..., the button, tile 12, is black"
        firsts.append(first)
        lefts.append(left)
        gap = None
    # Words after a citation belong to it until the next claim's own citation.
    return zip(firsts, [*lefts[1:], end])


def padding_citations(finding, citations):
    """Indexes of the citations whose whole claim is that their cells are empty.

    `citations` holds (start, end, [(lo, hi), ...]) spans of `finding`, in order.
    """
    parts, position = [], 0
    for start, end, _ in citations:
        parts += [finding[position:start], CITED * (end - start)]
        position = end
    text = ''.join([*parts, finding[position:]])
    accepted, index, start = set(), 0, 0
    for end in [*(match.start() for match in _SENTENCE.finditer(text)), len(text)]:
        inside = []
        while index < len(citations) and citations[index][0] < end:
            inside.append(index)
            index += 1
        if inside:
            accepted.update(_sentence(text, start, end, inside, citations))
        start = end + 1
    return accepted


def _sentence(text, start, end, inside, citations):
    claims = list(_claims(text, start, end))
    verdicts = []
    waiting = None  # "Tiles 10-14, tiles 15-19 are blank": a bare list shares the next claim's words.
    for first, last in claims:
        first = first if waiting is None else waiting
        text_only = re.sub(r'\b(?:and|or)\b', '', text[first:last], flags=re.I)
        if not re.search('[A-Za-z]', text_only):
            waiting = first
            continue
        waiting = None
        verdicts.append((first, last))
    if waiting is not None:
        verdicts.append((verdicts.pop()[0] if verdicts else waiting, end))
    accepted, refused = set(), set()
    for first, last in verdicts:
        members = [i for i in inside if first <= citations[i][0] < last]
        good = says_only_empty(text[first:last], [pair for i in members for pair in citations[i][2]])
        (accepted if good else refused).update(members)
    return accepted - refused  # Claims can overlap; one that says more decides.
