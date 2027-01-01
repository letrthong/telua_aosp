"""Text-only source scanner used by the code graph indexer.

Masks strings/comments (offsets and line numbers are preserved), joins
multi-line declarations and matches braces to find where each block ends.

This is a lightweight scanner, not a compiler front end. Known limits: C++
brace member-initialisers, unbalanced ``#if/#else`` branches, JavaScript regex
literals and nested quotes inside Kotlin/JS string templates.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import List, Optional, Tuple

CPP_EXTS = frozenset({".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"})
JS_EXTS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"})
KOTLIN_EXTS = frozenset({".kt", ".kts"})
# Languages where a newline can end a statement without ';'.
NEWLINE_EXTS = JS_EXTS | KOTLIN_EXTS

_COMMENT = r"(?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z))"
_TRIPLE = r'"""(?:\\.|[^\\])*?(?:"""|\Z)'
_KOTLIN_RAW = r'""".*?(?:"""+|\Z)'
_QUOTED = r'"(?:\\.|[^"\\\n])*"?' + r"|'(?:\\.|[^'\\\n])*'?"
_TEMPLATE = r"`(?:\\.|[^`\\])*`?"
_CPP_PREFIX = (
    r"(?P<directive>^[ \t]*#(?:\\\r?\n|[^\n])*)"
    r"|(?P<number>\b\d[\w.]*(?:'[\w.]+)+)"
    r'|(?P<raw>R"(?P<delim>[^()\\\s]{0,16})\(.*?\)(?P=delim)")'
)
_FLAGS = re.DOTALL | re.MULTILINE

_CPP_RE = re.compile(f"{_COMMENT}|{_CPP_PREFIX}|(?P<string>{_QUOTED})", _FLAGS)
_JS_RE = re.compile(f"{_COMMENT}|(?P<string>{_TEMPLATE}|{_QUOTED})", _FLAGS)
_KOTLIN_RE = re.compile(f"{_COMMENT}|(?P<string>{_KOTLIN_RAW}|{_QUOTED})", _FLAGS)
_JAVA_RE = re.compile(f"{_COMMENT}|(?P<string>{_TRIPLE}|{_QUOTED})", _FLAGS)

_NON_NEWLINE_RE = re.compile(r"[^\r\n]")
_SPACE_RE = re.compile(r"\s+")
# Noise before a declaration: leftover closers, C++ labels and annotations.
_LEADING_RE = re.compile(
    r"(?:[\s),;\]]+"
    r"|(?:public|private|protected|signals)(?:\s+(?:slots|Q_SLOTS))?\s*:(?!:)"
    r"|@(?!interface\b)[\w.:]+(?:\s*\([^()]*\))?)+"
)
_CONTINUES_AFTER = tuple(",:=(.+-*/&|?<[")
_CONTINUES_BEFORE = tuple("{:.,?=)&|]+-*/<>")


@dataclass
class Declaration:
    """One statement or block header with 1-based, inclusive line numbers."""

    text: str
    line: int
    end_line: int
    terminator: str  # "{", ";", "\n" or "" (closed by "}" or end of file)
    depth: int  # number of enclosing blocks
    start: int  # offset of ``text`` in the source
    stop: int  # end offset (exclusive) of the declaration in the source

    @property
    def has_body(self) -> bool:
        return self.terminator == "{"


def _blank(text: str) -> str:
    return _NON_NEWLINE_RE.sub(" ", text)


def _mask_match(match: "re.Match[str]") -> str:
    token = match.group(0)
    if match.lastgroup == "number":
        return token.replace("'", "_")
    if match.lastgroup in ("comment", "directive") or len(token) < 2:
        return _blank(token)
    # Keep the outer quotes so call arguments still look like arguments.
    last = token[-1] if token[-1] in "\"'`" else _blank(token[-1])
    return '"' + _blank(token[1:-1]) + ('"' if last.strip() else last)


def mask_source(text: str, ext: str) -> str:
    """Blank strings, comments and C++ directives without moving any offset.

    C/C++ ``#include`` lines are blanked too: read imports from the original.
    """
    ext = ext.lower()
    if ext in CPP_EXTS:
        pattern = _CPP_RE
    elif ext in JS_EXTS:
        pattern = _JS_RE
    elif ext in KOTLIN_EXTS:
        pattern = _KOTLIN_RE
    else:
        pattern = _JAVA_RE
    return pattern.sub(_mask_match, text)


class _DeclarationScanner:
    """Single pass over masked text that collects declarations."""

    def __init__(self, masked: str, newline_ends: bool) -> None:
        self._text = masked
        self._newline_ends = newline_ends
        self._newlines = [m.start() for m in re.finditer("\n", masked)]
        self._begin = 0
        self._parens = 0
        # Each open block: its declaration (if any) and the outer paren depth.
        self._stack: List[Tuple[Optional[Declaration], int]] = []
        self._found: List[Declaration] = []

    def scan(self) -> List[Declaration]:
        for match in re.finditer(r"[(){};\n]", self._text):
            self._handle(match.group(0), match.start())
        end = len(self._text)
        self._emit(end, "")
        while self._stack:
            self._close_block(end)
        return self._found

    def _handle(self, char: str, pos: int) -> None:
        if char == "(":
            self._parens += 1
        elif char == ")":
            self._parens = max(0, self._parens - 1)
        elif char == "{":
            self._stack.append((self._emit(pos, "{"), self._parens))
            self._parens = 0
        elif char == "}":
            self._emit(pos, "")
            self._close_block(pos)
            self._begin = pos + 1
        elif self._parens == 0 and (char == ";" or self._newline_ends_here(pos)):
            self._emit(pos, char)

    def _newline_ends_here(self, pos: int) -> bool:
        if not self._newline_ends:
            return False
        before = self._text[self._begin:pos].rstrip()
        if not before or before.endswith(_CONTINUES_AFTER):
            return False
        following = re.compile(r"\S").search(self._text, pos)
        return following is None or following.group(0) not in _CONTINUES_BEFORE

    def _emit(self, pos: int, terminator: str) -> Optional[Declaration]:
        begin, self._begin = self._begin, pos + 1
        leading = _LEADING_RE.match(self._text, begin, pos)
        start = leading.end() if leading else begin
        text = _SPACE_RE.sub(" ", self._text[start:pos]).strip()
        if not text:
            return None
        declaration = Declaration(
            text=text,
            line=self._line_at(start),
            end_line=self._line_at(pos),
            terminator=terminator,
            depth=len(self._stack),
            start=start,
            stop=pos,
        )
        self._found.append(declaration)
        return declaration

    def _close_block(self, pos: int) -> None:
        if not self._stack:
            return
        declaration, self._parens = self._stack.pop()
        if declaration is not None:
            declaration.end_line = self._line_at(pos)

    def _line_at(self, pos: int) -> int:
        # A newline belongs to the line it ends.
        return bisect_right(self._newlines, pos - 1) + 1


def scan_declarations(masked: str, ext: str) -> List[Declaration]:
    """Return declarations in source order from ``mask_source`` output."""
    return _DeclarationScanner(masked, ext.lower() in NEWLINE_EXTS).scan()
