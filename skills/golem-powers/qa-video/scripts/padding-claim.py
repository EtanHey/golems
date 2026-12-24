"""Decide whether a reader only described the empty cells of a short contact sheet.

dense-windows.sh always tiles 5x4, so a sheet with fewer than 20 frames ends in
black cells. A truthful reader may cite them. Two rules, chosen by the cells:

* A claim that cites exactly the whole padding (10-19 on a ten-frame sheet) is
  about the padding. Free wording: it must say the cells are empty, and every
  other word must be neutral. Any other word (button, list, opens) fails.
* Any other claim past the last frame may be an invented tile, so only a short
  fixed form passes: "Tile 12 is blank.", "Tiles 10, 11: black padding."
"""
import re

SHEET_CELLS = 20
MAX_CLAIM, MAX_SENTENCE = 400, 4000  # Longer text fails closed, which also keeps this cheap.
# visual-batch.py leaves this where it removed a quote or path. Never neutral here.
# Python counts it as whitespace, so the patterns below match a plain space, not \s.
REMOVED = '\x1f'
NOT_APPLICABLE = '\x1e'  # Left in place of "N/A" after a tile number, for the same reason. Read here as "none".
CITED = '\x00'  # Stands for one citation.


def words(text):
    return frozenset(text.split())


EMPTY = words('''black blacked blank blanks empty unused unfilled unpopulated unoccupied unassigned vacant void padding
    padded filler absent missing''')
NEGATORS = words('no not never none nothing without lack lacks lacking cannot zero')
# Denying one of these says a cell is empty ("no frames", "not used").
DENIED = words('''frame frames tile tiles content contents image images imagery picture pictures footage video clip
    recording screen visual visuals used filled populated occupied needed present applicable determined exist real actual
    valid visible corresponding correspond matching associated captured extracted recorded sampled rendered drawn source
    available shown part anything data information detail details observation observations''')
# Denying one of these fits padding but does not say it ("not analysed").
UNREAD = words('analysed analyzed evaluated reviewed described inspected examined assessed considered read reported '
               'seen observed')
NEUTRAL = words('''a an the i me each all both every any other others rest remaining remainder last final trailing extra
    spare leftover leaving to too also again so thus hence therefore then as because since due with of in on at for
    from by after past beyond and or but while whereas where which here there further more additional is are was were be
    been being appear appears look looks seem seems remain remains stay stays show shows showing display displays contain
    contains containing have has having hold holds carry carries lie lies fall falls fill throughout do does just only
    merely simply entirely completely fully totally purely wholly probably presumably evidently clearly apparently solid
    plain pure pitch uniform uniformly intentionally deliberately dark dummy tile tiles cell cells slot slots position
    positions space spaces area areas squares rectangles placeholders meaning noted ignore ignored ignoring skipped
    skipping disregarded excluded omitted''')
PRONOUNS = words('it its they them this that these those')  # Neutral only after the tiles: see _UNNAMED.
# A denial reaches to the next of these: "no frames, just black" is not "no black".
BREAKS = frozenset(',;:()=|–—-') | words('and because since so while but whereas with leaving')
NUMBERS = ('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen '
           'seventeen eighteen nineteen').split()

_EMPTY = r'(?:' + '|'.join(sorted(EMPTY)) + r')\b'
_NUMBER = r'(?:\d+|' + '|'.join(NUMBERS[1:]) + ')'  # "Zero frames" is a denial.
_FILM = r'(?:video|clip|recording|footage|window|cue|sequence|capture)'
_SHEET = r'(?:(?:contact|5x4|short|partial) )*(?:grid|sheet|layout)'
_NOT_USED = r'(?:ignored|skipped|disregarded|excluded|omitted)\b'
# Words that also name parts of an app (window, video, grid, prompt) are neutral
# only inside a phrase about the recording, the sheet or the question.
PHRASES = [(re.compile(pattern), replacement) for pattern, replacement in (
    (r'\b(?:as|per|following|according to|by) (?:the |your )?(?:(?:instructions?|prompt|question|request|guidance)\b|'
     r'(?:noted|expected|instructed|requested|told|stated|described|mentioned)\b)|^[ *_•-]*note(?: that|:)|\bi\.e\.', ', '),
    (r"\bi (?:cannot|can not|can['’]t|do not|don['’]t|did not|didn['’]t) (?:see|find|observe)\b", 'not'),
    (r'\bi (?:can )?(?:see|saw|find|found|observe|observed)\b', ' '),
    (r'\b(?:can|could|may|should|must) (?:safely )?be (?=' + _NOT_USED + ')', ' '),
    (r'\b(?:de)?void of\b', 'without'),
    (r'\bblacked out\b', 'black'),
    (r'\bfilled (?=with\b|only\b)|\bleft (?=' + _EMPTY + ')', ' '),
    (r'\bnothing (?:moves|moved|changes|changed|happens|happened)\b', ' '),  # True of a still frame too.
    (r'\b(nothing|no \w+) (?:else |more )?(?:to|worth) (?:report|see|show|describe|note|read)(?:ing)?\b', r'\1'),
    # Also true of a blurred frame, so this alone does not say "empty".
    (r'\bnothing (?:can|could) be (?:read|determined|described)\b', ' '),
    (r'\b(nothing|no \w+) (?:can|could) be (?:seen|observed|read|determined|described)\b', r'\1'),
    # The whole answer is "none": not "none blank" or "none of them".
    (r'(\x00[ *_)]*(?:[:=|—]|(?:is|are)\b)[ *_|(]*)none\b(?=[ *_|)]*(?:$|[(,;–—-]))', r'\1empty'),
    # Where the frames stop, and how many there are.
    (r'\b(?:out of|outside(?: of)?|past|beyond|after) (?:the )?(?:end of (?:the |this )?(?:' + _FILM + '|' + _SHEET
     + r')|(?:(?:last|final|captured|recorded|real|actual|valid|available|video|frame|tile|clip) )*(?:frames?|tile|image|'
     r'range|bounds|' + _FILM + r'))\b', ', missing, '),
    (r'\b(?:the |this )?(?:source )?(?:' + _FILM + '|' + _SHEET + r'|frames?) (?:has |had |have |is |are |was |were |just |'
     r'already |only )*(?:ends?|ended|stops?|stopped|finish(?:es|ed)|over|short|shorter|ran out|run out|half full|'
     r'half filled|partly filled|partial|incomplete)\b', ' '),
    (r'\b(?:the |this )?(?:video|clip|recording|' + _SHEET + r') (?:only |just )*(?:has|had|contains|holds) (?=(?:only |'
     r'just )*(?:no (?:more|further)|' + _NUMBER + r')\b)', ' '),
    (r'\b(?:only |just )*' + _NUMBER + r' (?:real |actual |valid |captured )*(?:frames|tiles)\b(?: (?:were |are )?(?:'
     r'captured|extracted|sampled|recorded|available|exist|existed|shown|used)\b)?', ' '),
    (r'\b(?:end|bottom half|lower half|last half|second half|other half|last part|final part) of (?=(?:the |this )?(?:'
     + _FILM + '|' + _SHEET + r')\b)', 'rest of '),
    (r'\b(?:in|on|of|for|from|within|inside) (?:the |this |a )?(?:' + _SHEET + r'|video|clip|recording|cue)\b', ' '),
    (r'\b' + _SHEET + r' (?=(?:cells|slots|positions|spaces|squares|tiles|padding)\b)', ' '),
    (r'\b(' + _EMPTY + r'|plain|solid) (?:background|pixels|frames?)\b', r'\1'),
)]
_ROWS = re.compile(r'\b(?:(?:bottom|last|final|lower|remaining|other|two|three) )+rows?\b|'
                   r'\brows? (?:\d ?(?:[-–,&]|and|to|through) ?)*[34]\b')  # The sheet's last row, counted from 0 or 1.
_ONWARD = re.compile(r'\x00 (?:onwards?|and (?:onwards?|up|later|beyond|after|everything (?:after|past|beyond)(?: it)?))\b')
_TOKEN = re.compile(r"[a-z]+(?:['’]t\b)?|\d+|\x1f|\S")
# "It is blank in tiles 10-19", "Missing from tiles 10-19": the subject is whatever was named before.
_PRONOUN = r'\b(?:' + '|'.join(sorted(PRONOUNS)) + r')\b'
_UNNAMED = re.compile(
    _PRONOUN + r'.*\x00|\b(?:in|on|at) \x00.*' + _PRONOUN + r'|\brest of \x00|'
    r'\bthe (?:area|space|cell|slot|position) .*\b(?:in|on|at) \x00|'
    r'^\W*(?:(?:is|are|was|were|only|just|all) )*(?!padding|filler)' + _EMPTY + r' (?:in|on|at|from|by) \x00')

_PLAIN = r'(?:black|blank|empty|unused|padding|no frames?)'
_FIXED_FORM = re.compile(
    r'[ ,;|(*_•–—-]*(?:(?:and|while|whereas|but) )?\x00(?:[ ,*_]*(?:and )?\x00)*'
    r'[ *_]*(?:[:=|(–—-]|(?:is|are|was|were)\b)?[ *_(]*' + _PLAIN + r'(?:[ ,(]+(?:(?:and|or) )?' + _PLAIN + r')?[ |)*_]*')

_SENTENCE = re.compile(r'[\n!]|(?<!\.)(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)\.(?![.\d]|[eg]\.)')
_SEPARATOR = re.compile(r'[;—]|(?<!\brows \d),| [-–] |(?<!\brows \d )\band\b|\b(?:while|whereas|but)\b')
_VERB = re.compile(r'\b(?:is|are|was|were|shows?|appears?|remains?|stays?|has|have|contains?)\b')
_WORD = re.compile(r'\b(?!(?:and|or)\b)[a-z]')
# A later part with its own subject: "..., leaving tiles 10-19 blank", "... and nothing is in tiles 10-19".
# Not "the list is full in tile 9 and empty in tile 12", which is still about the list.
_OWN_SUBJECT = re.compile(
    r'\W*(?:(?:and|while|whereas|but|so|then|with|the|all|only|' + _EMPTY + r') )*\x00(?! ?, ?(?:is|are|was|were)\b)|'
    r'[^\x00]*\b(?:(?:cells|slots|positions|squares|rest|remainder|padding|half|rows?|there|leaving)\b|'
    r'the (?:remaining|others?)\b|(?:nothing|no \w+) (?:is|are)\b)')


def _says_only_empty(text, count):
    """Free wording about all `count` padding cells: says they are empty, and nothing else."""
    if _ROWS.search(text):  # The sheet's own rows, not a table's: whole rows, and not "in" the tiles.
        if count % 5 or re.search(r'\b(?:in|on|at|of) \x00', text):
            return False
        text = _ROWS.sub('cells', text)
    for pattern, replacement in PHRASES:
        text = pattern.sub(replacement, text)
    text = re.sub(' +', ' ', text)
    if _UNNAMED.search(text):
        return False
    empty = denied = pending = False  # `pending`: a denial that has not reached its word yet.
    for token in _TOKEN.findall(text):
        if token in BREAKS:
            denied = pending  # "not (at all) black" still denies "black".
        elif token in NEGATORS or token.endswith(("'t", '’t')):
            if denied:
                return False
            denied, pending, empty = True, token != 'nothing', empty or token == 'nothing'
        elif token in EMPTY:
            if denied:  # "not blank"
                return False
            empty = True
        elif denied and token in DENIED | UNREAD:
            pending, empty = False, empty or token in DENIED
        elif not (token in NEUTRAL or token in PRONOUNS or token in (CITED, '*', '_', str(count), NUMBERS[count])):
            return False
    return empty and not pending


def _describes_padding(claim, cited, tile_count):
    if len(claim) > MAX_CLAIM or any(lo < 0 or hi >= SHEET_CELLS for lo, hi in cited):
        return False
    # "The video ended at tile 9; tiles 10-19 are blank": the last frame only marks where padding starts.
    cells = sorted(cell for lo, hi in cited if (lo, hi) != (tile_count - 1,) * 2 for cell in range(lo, hi + 1))
    if cells == [tile_count] and _ONWARD.search(claim):
        cells, claim = list(range(tile_count, SHEET_CELLS)), _ONWARD.sub(CITED, claim)
    # With a single padding cell, citing all of it is the same as naming one tile.
    if cells != list(range(tile_count, SHEET_CELLS)) or len(cells) == 1:
        return bool(_FIXED_FORM.fullmatch(claim))
    return _says_only_empty(claim, len(cells))


def _claims(sentence):
    """Cut a sentence where both sides cite tiles; (start, end) of each claim."""
    parts, left, word = [], 0, _WORD.search(sentence)
    for cut in [*(match.start() for match in _SEPARATOR.finditer(sentence)), len(sentence)]:
        before = sentence[left:cut]
        # "Tiles 10-14, tiles 15-19 are blank" and "the button in tile 9 and tile 12 is black" are lists.
        if cut < len(sentence) and (not word or word.start() >= cut or sentence.startswith('and', cut)
                                    and before.rstrip().endswith(CITED) and not _VERB.search(before)):
            continue
        if CITED in before:
            own = not parts or word and word.start() < cut and _OWN_SUBJECT.match(before)
            parts.append((left if parts and own else 0, left))
        left, word = cut, _WORD.search(sentence, cut)
    # Words after a citation belong to it until the next part that cites tiles.
    return [(first, parts[i + 1][1] if i + 1 < len(parts) else len(sentence)) for i, (first, _) in enumerate(parts)]


def padding_citations(finding, citations, tile_count):
    """Indexes of the citations that only say padding is empty.

    `citations` holds (start, end, [(lo, hi), ...]) spans of `finding`, in order.
    """
    pieces, position = [], 0
    for start, end, _ in citations:
        pieces.append(finding[position:start])
        position = end
    text = CITED.join(piece.replace(CITED, REMOVED) for piece in [*pieces, finding[position:]])
    text = text.replace(NOT_APPLICABLE, 'none')
    accepted, refused, index = set(), set(), 0
    for sentence in _SENTENCE.split(re.sub(r'[^\S\n\x1f]+', ' ', text.lower())):
        for first, last in _claims(sentence) if len(sentence) <= MAX_SENTENCE else ():
            members = range(index + sentence.count(CITED, 0, first), index + sentence.count(CITED, 0, last))
            good = _describes_padding(sentence[first:last], [pair for i in members for pair in citations[i][2]], tile_count)
            (accepted if good else refused).update(members)
        index += sentence.count(CITED)
    return accepted - refused  # Claims can overlap; one that says more decides.
