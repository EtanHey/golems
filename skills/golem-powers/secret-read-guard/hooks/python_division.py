"""Which `/` in Python code divide numbers, and so name no path?

Decided on the parsed code. A `/` counts only when one side is surely a number
and neither side is a string or a pathlib value as far as the code shows (a
path divided by a number is a TypeError). Everything else is left out, so the
caller judges it as text: code that does not parse, code that defines a class or
a division method (it may give `/` its own meaning), code that also builds a path
with `/`, and a division nothing here can place.
"""
from __future__ import annotations

import ast
import re
import sys
import warnings

NUMBER, UNKNOWN, TEXT = 0, 1, 2  # ordered: a value that may be either is the higher one

_TEXT_NAMES = frozenset("""str repr ascii bytes bytearray chr input format open environ getenv environb sep
Path PurePath PosixPath PurePosixPath WindowsPath PureWindowsPath cwd home getcwd gettempdir mkdtemp
join joinpath expanduser expandvars abspath realpath normpath relpath dirname basename resolve absolute
with_name with_suffix with_stem relative_to readlink read_text read_bytes read readline readlines
strip lstrip rstrip replace lower upper decode encode glob iglob rglob iterdir listdir fspath
parent parents name stem suffix root drive anchor argv executable""".split())
_NUMBER_CALLS = frozenset(("int", "float", "len", "ord"))
# What may stand around the operator: brackets, line joins and whole comments.
_GAP = re.compile(r"(?:[\s()\\]|#[^\n]*\n)*(//?)(?:[\s()\\]|#[^\n]*\n)*")
_ADDS = frozenset(("append", "appendleft", "extend", "add", "insert", "update", "setdefault"))
_PASSES = 20
_MAX_BINDINGS = 5000  # defaults x parameters and arguments x parameters grow fast
_CODING = re.compile(r"coding[:=](?![ \t]*utf-?8\b)", re.I)


class _Kinds:
    """What each name and expression may hold: a number, text/a path, or unknown."""

    def __init__(self, tree):
        self.bound = {}  # name -> [an expression bound to it, or a kind]
        self.stored = 0  # how many values `bound` and `params` hold
        self.params = {}  # function name -> its parameter names
        nodes = list(ast.walk(tree))
        for node in nodes:
            self._collect(node)
        for node in nodes:
            if isinstance(node, ast.Call):
                self._collect_call(node)
        self.names = dict.fromkeys(self.bound, NUMBER)
        for _ in range(_PASSES):
            self.memo = {}
            names = {name: max(map(self._value, values)) for name, values in self.bound.items()}
            if names == self.names:
                return
            self.names = names
        raise ValueError("bindings did not settle")

    def _value(self, value):
        return value if isinstance(value, int) else self.of(value)

    def _store(self, table, name, values):
        self.stored += len(values)
        if self.stored > _MAX_BINDINGS:
            raise ValueError("too many bindings")
        table.setdefault(name, []).extend(values)

    def _bind(self, target, value):
        if isinstance(target, ast.Name):
            self._store(self.bound, target.id, [value])
        elif isinstance(target, ast.Starred):
            self._bind(target.value, value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for part in target.elts:
                self._bind(part, value)
        elif isinstance(target, (ast.Subscript, ast.Attribute)):
            self._bind(target.value, value)  # x[0] = "a": x may hold text

    def _collect(self, node):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                self._bind(target, node.value)
        elif isinstance(node, (ast.AugAssign, ast.NamedExpr)):
            self._bind(node.target, node.value)
        elif isinstance(node, ast.AnnAssign):
            self._bind(node.target, node.value or UNKNOWN)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            self._bind(node.target, node.iter)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    self._bind(item.optional_vars, item.context_expr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            returns = [n.value for n in ast.walk(node)
                       if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) and n.value is not None]
            self._store(self.bound, node.name, returns or [UNKNOWN])
            self._store(self.params, node.name, self._arguments(node.args))
        elif isinstance(node, ast.Lambda):
            self._arguments(node.args)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                kind = TEXT if alias.name in _TEXT_NAMES else UNKNOWN
                self._store(self.bound, alias.asname or alias.name.split(".")[0], [kind])

    def _arguments(self, node):
        names = [arg.arg for arg in node.posonlyargs + node.args + node.kwonlyargs + [node.vararg, node.kwarg] if arg]
        values = [UNKNOWN] + [value for value in node.defaults + node.kw_defaults if value is not None]
        for name in names:
            self._store(self.bound, name, values)
        return names

    def _collect_call(self, node):
        """A value added to a container, or passed to a function defined here (any parameter)."""
        func = node.func
        for value in node.args + [k.value for k in node.keywords]:
            if isinstance(func, ast.Attribute) and func.attr in _ADDS:
                self._bind(func.value, value)
            elif isinstance(func, ast.Name):
                for name in self.params.get(func.id, ()):
                    self._store(self.bound, name, [value])

    def of(self, node):
        kind = self.memo.get(id(node))
        if kind is None:
            kind = self.memo[id(node)] = self._of(node)
        return kind

    def _most(self, nodes):
        return max(map(self.of, nodes), default=UNKNOWN)

    def _of(self, node):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (str, bytes)):
                return TEXT
            return NUMBER if isinstance(node.value, (int, float, complex)) else UNKNOWN
        if isinstance(node, ast.JoinedStr):
            return TEXT
        if isinstance(node, ast.Name):
            return self.names.get(node.id, TEXT if node.id in _TEXT_NAMES else UNKNOWN)
        if isinstance(node, ast.BinOp):
            left, right = self.of(node.left), self.of(node.right)
            if TEXT in (left, right):
                return TEXT
            if isinstance(node.op, ast.Pow):
                return NUMBER  # neither str nor a path has a power
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Sub)):
                return min(left, right)
            return max(left, right)
        if isinstance(node, ast.UnaryOp):
            return self.of(node.operand)
        if isinstance(node, ast.BoolOp):
            return self._most(node.values)
        if isinstance(node, ast.IfExp):
            return self._most((node.body, node.orelse))
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return self._most(node.elts)  # a container counts as what it holds
        if isinstance(node, ast.Dict):
            return self._most(node.values)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.of(node.elt)
        if isinstance(node, ast.DictComp):
            return self.of(node.value)
        if isinstance(node, (ast.Subscript, ast.Starred, ast.Await, ast.NamedExpr)):
            return self.of(node.value)
        if isinstance(node, ast.Lambda):
            return self.of(node.body)
        if isinstance(node, ast.Attribute):
            return TEXT if node.attr in _TEXT_NAMES else UNKNOWN
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _NUMBER_CALLS and func.id not in self.names:
                return NUMBER
            return max(self.of(func), UNKNOWN) if isinstance(func, ast.Attribute) else self.of(func)
        return UNKNOWN


def _parse(code):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(code)


_DOC = re.compile(rb"(?m)^[ \t]*(/\*\*)(?=\s)")


def _data_values(stmt):
    """Only literal data, print, or the content argument of a fixed file write."""
    if (isinstance(stmt, ast.ImportFrom) and stmt.module == "pathlib" and not stmt.level
            and len(stmt.names) == 1 and stmt.names[0].name == "Path" and not stmt.names[0].asname):
        return []
    if isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) and t.id not in ("print", "Path")
                                            for t in stmt.targets):
        return [stmt.value]
    if not isinstance(stmt, ast.Expr):
        return None
    call = stmt.value
    if not isinstance(call, ast.Call):
        return [call]
    if call.keywords:
        return None
    func = call.func
    if isinstance(func, ast.Name) and func.id == "print":
        return list(call.args)
    if isinstance(func, ast.Attribute) and func.attr == "write_text" and len(call.args) == 1:
        path = func.value
        if (isinstance(path, ast.Call) and isinstance(path.func, ast.Name) and path.func.id == "Path"
                and not path.keywords and len(path.args) == 1 and isinstance(path.args[0], ast.Constant)):
            return list(call.args)
    return None


def literal_source_write(code):
    """Recognize exactly a Path import and one write_text of a literal."""
    try:
        if any(_CODING.search(line) for line in code.splitlines()[:2]):
            return None
        body = _parse(code).body
        if len(body) != 2 or not isinstance(body[0], ast.ImportFrom) or _data_values(body[0]) != []:
            return None
        stmt = body[1]
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Attribute) and _data_values(stmt)):
            return None
        target = stmt.value.func.value.args[0].value
        data = stmt.value.args[0]
        if isinstance(target, str) and isinstance(data, ast.Constant) and isinstance(data.value, str):
            return target, ast.get_source_segment(code, data), data.value
    except (SyntaxError, ValueError, LookupError, RecursionError, MemoryError):
        pass
    return None


_SEARCH = {"replace", "find", "rfind", "index", "count", "startswith", "endswith", "split", "partition"}
_OPENING = re.compile(rb"(?:^|(?<=\n)|(?<=\\n))(/\*\*)(?=$|\s|\\n)")


def _search_text(code, tree, starts):
    """Mask only a literal search term's opening, leaving all other text visible."""
    raw = bytearray(code, "utf-8")
    imports = {n.asname or n.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.alias)}
    if "*" in imports:
        return code
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and node.args and isinstance(node.func, ast.Attribute)
                and node.func.attr in _SEARCH):
            receiver = node.func.value
            term = node.args[0]
        elif (isinstance(node, ast.Compare) and len(node.ops) == 1
              and isinstance(node.ops[0], (ast.In, ast.NotIn))):
            receiver = node.comparators[0]
            term = node.left
        else:
            continue
        while isinstance(receiver, ast.Attribute):
            receiver = receiver.value
        if isinstance(receiver, ast.Name) and receiver.id in imports:
            continue
        if not isinstance(term, ast.Constant) or not isinstance(term.value, str):
            continue
        start = starts[term.lineno - 1] + term.col_offset
        end = starts[term.end_lineno - 1] + term.end_col_offset
        literal = raw[start:end]
        width = 3 if literal.startswith((b"\"\"\"", b"'''")) else 1
        body = literal[width:-width]
        if body.replace(b"\\n", b"\n") != term.value.encode("utf-8"):
            continue  # adjacent literals, prefixes or other escapes
        for match in _OPENING.finditer(body):
            pos = start + width + match.start(1)
            raw[pos:pos + 3] = b"   "
    return raw.decode("utf-8")


def documentation_text(code):
    """Mask only doc delimiters in passive data. A later unknown use of a
    variable anywhere in the program cancels the entire exemption.
    """
    try:
        tree = _parse(code)
        if any(_CODING.search(line) for line in re.split(r"\r\n|\r|\n", code, maxsplit=2)[:2]):
            return code
        raw = bytearray(code, "utf-8")
        starts = [0] + [m.end() for m in re.finditer(rb"\r\n|\r|\n", raw)]
        for stmt in tree.body:
            values = _data_values(stmt)
            if values is None:
                return _search_text(code, tree, starts)
            while values:
                node = values.pop()
                if isinstance(node, (ast.List, ast.Tuple)):
                    values.extend(node.elts)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    start = starts[node.lineno - 1] + node.col_offset
                    end = starts[node.end_lineno - 1] + node.end_col_offset
                    literal = raw[start:end]
                    width = 3 if literal.startswith((b"\"\"\"", b"'''")) else 1
                    body = literal[width:-width]
                    if body != node.value.encode("utf-8"):
                        continue  # escapes, prefixes, or adjacent literals
                    previous_end = 0
                    for match in _DOC.finditer(body):
                        if match.start(1) < previous_end:
                            continue
                        pos = start + width + match.start(1)
                        raw[pos:pos + 3] = b"   "
                        end = body.find(b"*/", match.end(1))
                        if end < 0:
                            break
                        previous_end = end + 2
                        pos = start + width + end
                        raw[pos:pos + 2] = b"  "
                elif not isinstance(node, (ast.Name, ast.Constant)):
                    return _search_text(code, tree, starts)
        return raw.decode("utf-8")
    except (SyntaxError, ValueError, LookupError, RecursionError, MemoryError):
        return code


def division_offsets(code, *, literals_only=False):
    """Offsets of every `/` character that divides numbers; empty when unsure."""
    try:
        return _offsets(code, _parse(code), literals_only)
    except (SyntaxError, ValueError, LookupError, RecursionError, MemoryError):
        return frozenset()


def _literal_divisor(node):
    def number(value):
        return isinstance(value, ast.Constant) and type(value.value) in (int, float, complex)

    return number(node) or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow)
                            and number(node.left) and number(node.right))


def _offsets(code, tree, literals_only):
    if any(_CODING.search(line) for line in re.split(r"\r\n|\r|\n", code, maxsplit=2)[:2]):
        return frozenset()  # Python reads the file in another encoding than this text
    if "div__" in code or any(isinstance(node, ast.ClassDef) for node in ast.walk(tree)):
        return frozenset()
    kinds = _Kinds(tree)
    # ast counts lines as Python does and columns in UTF-8 bytes.
    raw = code.encode("utf-8")
    starts = [0] + [m.end() for m in re.finditer(rb"\r\n|\r|\n", raw)]
    out, stack = set(), [(tree, False)]
    while stack:
        # `numeric`: the value is used in a way no path supports.
        node, numeric = stack.pop()
        if isinstance(node, ast.FormattedValue) and sys.version_info < (3, 12):
            continue  # older parsers misplace code inside an f-string
        inner = False
        division = isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv))
        if division and kinds.of(node) == TEXT:
            return frozenset()  # a path is built here
        if isinstance(node, ast.BinOp) and kinds.of(node) != TEXT:
            inner = True
            if division:
                inner = numeric or NUMBER in (kinds.of(node.left), kinds.of(node.right))
                if literals_only and not _literal_divisor(node.right):
                    inner = False
                start = starts[node.left.end_lineno - 1] + node.left.end_col_offset
                gap = raw[start:starts[node.right.lineno - 1] + node.right.col_offset].decode("utf-8")
                match = _GAP.fullmatch(gap) if inner else None
                if match:
                    at = start if len(raw) == len(code) else len(raw[:start].decode("utf-8"))
                    out.update(range(at + match.start(1), at + match.end(1)))
        stack.extend((child, inner) for child in ast.iter_child_nodes(node))
    return frozenset(out)
