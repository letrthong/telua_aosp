# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ==============================================================================
"""
code_structure_engine.py — AST and Structure-Aware Code Analysis Engine.

Solves the naive line/character slicing problem for AI code understanding:
1. Outline generation: View high-level symbols (classes, interfaces, methods, functions)
   with exact line numbers without flooding token context.
2. Complete Symbol Extraction: Fetch complete function bodies from signature to closing
   brace with enclosing class header context and javadoc/docstrings.
3. Smart Boundary Snapping: Automatically snap line-based chunk boundaries forward so
   functions are never severed in half.
4. Function-as-a-Chunk Vector Indexing: Slices code files into AST/method units with
   context headers for ChromaDB semantic search.
"""

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import pygments
    from pygments.lexers import get_lexer_for_filename, get_lexer_by_name
    from pygments.token import Token
    _HAS_PYGMENTS = True
except ImportError:
    _HAS_PYGMENTS = False


@dataclass
class CodeSymbol:
    """Represents a code symbol (method, function, class, interface)."""
    name: str
    kind: str  # "class", "interface", "method", "function", "struct", "enum"
    signature: str
    start_line: int       # 1-based start line (including docstring/comments if present)
    signature_line: int   # 1-based line where signature statement starts
    end_line: int         # 1-based end line (closing brace or block end)
    docstring: str = ""
    enclosing_class: str = ""
    body: str = ""


@dataclass
class ParsedCodeStructure:
    """Structure map of a parsed code file."""
    filename: str
    language: str
    total_lines: int
    package: str = ""
    imports: List[str] = field(default_factory=list)
    classes: List[CodeSymbol] = field(default_factory=list)
    methods: List[CodeSymbol] = field(default_factory=list)
    header_context: str = ""  # Package, imports, class header, top member fields


class CodeStructureEngine:
    """Unified AST and structure-aware code analysis engine for Telua AOSP."""

    # Strict declaration matcher applied to the cleaned header text BEFORE the opening '{'
    _METHOD_DECL_RE = re.compile(
        r"^(?:@[\w.]+(?:\([^)]*\))?\s+)*"
        r"(?:(?:public|private|protected|static|final|synchronized|abstract|default|native|"
        r"override|suspend|inline|virtual|constexpr|explicit|extern|friend|async|export|"
        r"fun|func|fn|pub|unsafe|internal|open|operator|infix|tailrec)\s+)*"
        r"(?:<[^<>]+>\s+)?"
        r"(?:(?:[\w.<>\[\],\?\*&:~]+)\s+)*"
        r"((?:[a-zA-Z_][\w]*::)?~?[a-zA-Z_][\w]*)\s*\(([^;{}]*)\)\s*"
        r"(?:throws\s+[\w.,\s]+)?\s*"
        r"(?:const|noexcept(?:\([^)]*\))?|override|final|mutable|\->\s*[\w.<>\[\],\?\*&:\s]+|:\s*[\w.<>\[\],\?\s]+)*\s*$",
        re.DOTALL,
    )

    _NON_METHOD_KEYWORDS = frozenset({
        "if", "else", "for", "while", "switch", "catch", "synchronized",
        "try", "finally", "do", "return", "throw", "new", "sizeof", "typeof",
        "delete", "case", "default", "assert", "super", "this", "class",
        "interface", "enum", "record", "struct", "namespace", "package", "import",
    })

    _CLASS_RE = re.compile(
        r"^\s*(?:(?:public|private|protected|static|final|abstract|sealed|open|data|internal|export|default)\s+)*"
        r"(class|interface|enum|record|struct|object|namespace)\s+([a-zA-Z_][\w]*)",
        re.MULTILINE,
    )

    _PACKAGE_RE = re.compile(r"^\s*package\s+([\w\.]+);?", re.MULTILINE)
    _IMPORT_RE = re.compile(r"^\s*(?:import|#include)\s+([^\n;]+);?", re.MULTILINE)

    @classmethod
    def detect_language(cls, filename_or_ext: str) -> str:
        """Infer programming language from file extension."""
        ext = Path(filename_or_ext).suffix.lower()
        mapping = {
            ".py": "python",
            ".java": "java",
            ".kt": "kotlin",
            ".kts": "kotlin",
            ".c": "c",
            ".cpp": "cpp",
            ".cc": "cpp",
            ".cxx": "cpp",
            ".h": "cpp",
            ".hpp": "cpp",
            ".cs": "csharp",
            ".js": "javascript",
            ".jsx": "javascript",
            ".ts": "typescript",
            ".tsx": "typescript",
            ".rs": "rust",
            ".go": "go",
            ".aidl": "aidl",
            ".sh": "bash",
            ".bp": "blueprint",
        }
        return mapping.get(ext, "text")

    @classmethod
    def parse_text(cls, content: str, filename_or_ext: str = "") -> ParsedCodeStructure:
        """Parse source text into structural symbols (AST/Brace tracker)."""
        lang = cls.detect_language(filename_or_ext)
        lines = content.splitlines()
        total_lines = len(lines)

        if lang == "python":
            return cls._parse_python(content, filename_or_ext, lines)
        elif lang in ("java", "kotlin", "cpp", "c", "csharp", "javascript", "typescript", "rust", "go", "aidl"):
            return cls._parse_brace_code(content, filename_or_ext, lang, lines)
        else:
            # Fallback for plain text or generic files
            return ParsedCodeStructure(
                filename=filename_or_ext,
                language=lang,
                total_lines=total_lines,
                header_context="\n".join(lines[:min(30, total_lines)]),
            )

    @classmethod
    def _parse_python(cls, content: str, filename: str, lines: List[str]) -> ParsedCodeStructure:
        """Parse Python source using standard AST."""
        structure = ParsedCodeStructure(
            filename=filename,
            language="python",
            total_lines=len(lines),
        )

        try:
            tree = ast.parse(content)
        except Exception:
            # If syntax error, return partial structure
            structure.header_context = "\n".join(lines[:min(40, len(lines))])
            return structure

        # Collect imports
        for node in ast.iter_child_nodes(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    structure.imports.append(f"import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                names = ", ".join(a.name for a in node.names)
                structure.imports.append(f"from {mod} import {names}")

        def _get_docstring_start(node: ast.AST) -> int:
            return getattr(node, "lineno", 1)

        # Walk classes and functions
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                cls_doc = ast.get_docstring(node) or ""
                cls_sym = CodeSymbol(
                    name=node.name,
                    kind="class",
                    signature=f"class {node.name}:",
                    start_line=node.lineno,
                    signature_line=node.lineno,
                    end_line=getattr(node, "end_lineno", node.lineno),
                    docstring=cls_doc,
                    body="\n".join(lines[node.lineno - 1 : getattr(node, "end_lineno", node.lineno)]),
                )
                structure.classes.append(cls_sym)

                # Methods inside class
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        m_doc = ast.get_docstring(item) or ""
                        sig_args = [a.arg for a in item.args.args]
                        prefix = "async def " if isinstance(item, ast.AsyncFunctionDef) else "def "
                        sig = f"{prefix}{item.name}({', '.join(sig_args)})"
                        
                        # Find decorator start line if any
                        start_l = item.lineno
                        if item.decorator_list:
                            start_l = min(d.lineno for d in item.decorator_list)

                        end_l = getattr(item, "end_lineno", item.lineno)
                        method_sym = CodeSymbol(
                            name=item.name,
                            kind="method",
                            signature=sig,
                            start_line=start_l,
                            signature_line=item.lineno,
                            end_line=end_l,
                            docstring=m_doc,
                            enclosing_class=node.name,
                            body="\n".join(lines[start_l - 1 : end_l]),
                        )
                        structure.methods.append(method_sym)

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f_doc = ast.get_docstring(node) or ""
                sig_args = [a.arg for a in node.args.args]
                prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
                sig = f"{prefix}{node.name}({', '.join(sig_args)})"

                start_l = node.lineno
                if node.decorator_list:
                    start_l = min(d.lineno for d in node.decorator_list)

                end_l = getattr(node, "end_lineno", node.lineno)
                func_sym = CodeSymbol(
                    name=node.name,
                    kind="function",
                    signature=sig,
                    start_line=start_l,
                    signature_line=node.lineno,
                    end_line=end_l,
                    docstring=f_doc,
                    enclosing_class="",
                    body="\n".join(lines[start_l - 1 : end_l]),
                )
                structure.methods.append(func_sym)

        # Build header context: imports + class definitions + docstring
        hdr_lines = []
        if structure.imports:
            hdr_lines.extend(structure.imports[:15])
        for c in structure.classes:
            hdr_lines.append(f"class {c.name}: ...")
        structure.header_context = "\n".join(hdr_lines) if hdr_lines else "\n".join(lines[:min(30, len(lines))])

        return structure

    @classmethod
    def _strip_comments_and_strings(cls, lines: List[str]) -> Tuple[List[str], List[Tuple[int, str]], List[int]]:
        """Strip line/block comments and string/char literals per line in O(N).

        Returns:
            cleaned_lines: 0-indexed list of code-only line strings (same length as `lines`)
            brace_tokens:  list of (1-based line_no, '{' | '}') in source order
            line_depths:   1-indexed depth list (index i = brace depth at START of line i)
        """
        cleaned_lines: List[str] = []
        brace_tokens: List[Tuple[int, str]] = []
        line_depths: List[int] = [0] * (len(lines) + 2)
        in_block_comment = False
        cur_depth = 0

        for idx, line in enumerate(lines, 1):
            line_depths[idx] = cur_depth
            out_chars: List[str] = []
            i = 0
            n = len(line)
            while i < n:
                if in_block_comment:
                    end_c = line.find("*/", i)
                    if end_c != -1:
                        in_block_comment = False
                        i = end_c + 2
                    else:
                        break
                elif i + 1 < n and line[i] == "/" and line[i + 1] == "*":
                    in_block_comment = True
                    i += 2
                elif i + 1 < n and line[i] == "/" and line[i + 1] == "/":
                    break
                elif line[i] in ('"', "'"):
                    quote = line[i]
                    out_chars.append(" ")
                    i += 1
                    while i < n and line[i] != quote:
                        if line[i] == "\\" and i + 1 < n:
                            i += 2
                        else:
                            i += 1
                    if i < n:
                        i += 1
                else:
                    ch = line[i]
                    out_chars.append(ch)
                    if ch == "{":
                        brace_tokens.append((idx, "{"))
                        cur_depth += 1
                    elif ch == "}":
                        brace_tokens.append((idx, "}"))
                        cur_depth = max(0, cur_depth - 1)
                    i += 1
            cleaned_lines.append("".join(out_chars))

        return cleaned_lines, brace_tokens, line_depths

    @classmethod
    def _find_matching_brace(
        cls,
        cleaned_lines: List[str],
        brace_tokens: List[Tuple[int, str]],
        start_line: int,
        max_header_lines: int = 8,
    ) -> Tuple[int, int, str]:
        """Scan forward from `start_line` to find the opening '{' of a declaration and its matching '}'.

        Strictly rejects if ';' or '}' appears BEFORE the opening '{' (prevents matching method
        calls like `return systemStateToString(state);` or `setRestrictionModeForFocus(mode);`
        to the next method's opening brace).

        Returns:
            (open_line, end_line, header_before_brace) or (-1, -1, "") if invalid.
        """
        total = len(cleaned_lines)
        limit_line = min(total, start_line + max_header_lines - 1)
        header_parts: List[str] = []
        open_line = -1
        brace_col_idx = -1

        for ln in range(start_line, limit_line + 1):
            cline = cleaned_lines[ln - 1]
            # Scan character by character for ';', '}', or '{'
            for ch_i, ch in enumerate(cline):
                if ch in (";", "}"):
                    # Statement terminator or closing brace BEFORE opening '{' -> NOT a block declaration
                    return -1, -1, ""
                if ch == "{":
                    header_parts.append(cline[:ch_i])
                    open_line = ln
                    brace_col_idx = ch_i
                    break
            if open_line != -1:
                break
            header_parts.append(cline)

        if open_line == -1:
            return -1, -1, ""

        # Count how many '{' appear on `open_line` before `brace_col_idx` (usually 0)
        braces_before_on_line = sum(1 for c in cleaned_lines[open_line - 1][:brace_col_idx] if c in ("{", "}"))

        # Locate exact index in brace_tokens for this opening '{'
        open_tok_idx = -1
        seen_on_line = 0
        for b_idx, (b_line, b_val) in enumerate(brace_tokens):
            if b_line < open_line:
                continue
            if b_line > open_line:
                break
            if seen_on_line == braces_before_on_line and b_val == "{":
                open_tok_idx = b_idx
                break
            seen_on_line += 1

        if open_tok_idx == -1:
            return -1, -1, ""

        # Walk forward from open_tok_idx to find matching '}'
        depth = 1
        end_line = open_line
        for b_idx in range(open_tok_idx + 1, len(brace_tokens)):
            b_line, b_val = brace_tokens[b_idx]
            if b_val == "{":
                depth += 1
            elif b_val == "}":
                depth -= 1
                if depth == 0:
                    end_line = b_line
                    break

        header_text = " ".join(p.strip() for p in header_parts if p.strip())
        header_text = re.sub(r"\s+", " ", header_text).strip()
        header_text = re.sub(r"\(\s+", "(", header_text)
        header_text = re.sub(r"\s+\)", ")", header_text)
        return open_line, end_line, header_text

    @classmethod
    def _parse_brace_code(
        cls, content: str, filename: str, lang: str, lines: List[str]
    ) -> ParsedCodeStructure:
        """Parse C-family, Java, Kotlin curly-brace languages with lexical brace-depth & member tracking."""
        structure = ParsedCodeStructure(
            filename=filename,
            language=lang,
            total_lines=len(lines),
        )

        # Extract package and imports
        pkg_m = cls._PACKAGE_RE.search(content)
        if pkg_m:
            structure.package = pkg_m.group(1).strip()

        for imp in cls._IMPORT_RE.finditer(content):
            structure.imports.append(imp.group(0).strip())

        cleaned_lines, brace_tokens, line_depths = cls._strip_comments_and_strings(lines)

        # Step 1: Detect all class / interface / enum / record / struct / namespace scopes
        # Record (open_depth, start_line, end_line, name, kind) so we know valid member depths
        scope_records: List[Tuple[int, int, int, str, str]] = []
        for idx, cline in enumerate(cleaned_lines, 1):
            m_cls = cls._CLASS_RE.search(cline)
            if not m_cls:
                continue
            kind = m_cls.group(1)
            name = m_cls.group(2)
            open_line, end_line, hdr = cls._find_matching_brace(cleaned_lines, brace_tokens, idx, max_header_lines=6)
            if open_line == -1:
                continue
            open_depth = line_depths[idx] + 1
            scope_records.append((open_depth, idx, end_line, name, kind))
            if kind != "namespace":
                structure.classes.append(
                    CodeSymbol(
                        name=name,
                        kind=kind,
                        signature=hdr or lines[idx - 1].strip(),
                        start_line=idx,
                        signature_line=idx,
                        end_line=end_line,
                        enclosing_class="",
                        body="\n".join(lines[idx - 1 : end_line]),
                    )
                )

        # Languages where methods MUST be declared inside a class/interface/enum/record
        class_member_only = lang in ("java", "csharp", "aidl")

        # Step 2: Scan lines at valid declaration depths only (NEVER inside another method body)
        occupied_until = 0
        total_lines = len(lines)
        idx = 1
        while idx <= total_lines:
            if idx <= occupied_until:
                idx += 1
                continue

            cline = cleaned_lines[idx - 1].strip()
            if not cline or "(" not in cline:
                idx += 1
                continue

            # Strip leading inline annotations (e.g. `@Override public void dump(...)`, `@GuardedBy("mLock") private void foo(...)`)
            # Standalone annotation lines (nothing left after stripping) are skipped here and attached as doc_lines below.
            cline_no_ann = re.sub(r"^(?:@[\w.]+(?:\([^)]*\))?\s*)+", "", cline).strip()
            if not cline_no_ann or "(" not in cline_no_ann:
                idx += 1
                continue

            # Quick reject statements, assignments, control flow
            if cline_no_ann.startswith(("//", "/*", "*", "}", "{", ".", "return ", "throw ", "new ", "case ", "else")):
                idx += 1
                continue
            if cline_no_ann.startswith(("if ", "if(", "for ", "for(", "while ", "while(", "switch ", "switch(", "catch ", "catch(", "synchronized(", "synchronized ")):
                idx += 1
                continue

            cur_depth = line_depths[idx]

            # Find innermost enclosing scope (class / struct / interface / enum / namespace)
            enclosing_scope = None
            min_span = float("inf")
            for s_depth, s_start, s_end, s_name, s_kind in scope_records:
                if s_start < idx <= s_end:
                    span = s_end - s_start
                    if span < min_span:
                        min_span = span
                        enclosing_scope = (s_depth, s_start, s_end, s_name, s_kind)

            # Enforce strict member-declaration depth:
            # - If inside a class/interface/enum/struct/namespace, line depth MUST equal that scope's open_depth
            #   (otherwise we are inside a method body or nested control block!).
            # - If outside any scope, line depth MUST be 0 (and allowed only for languages with top-level functions).
            if enclosing_scope is not None:
                if cur_depth != enclosing_scope[0]:
                    idx += 1
                    continue
            else:
                if class_member_only or cur_depth != 0:
                    idx += 1
                    continue

            # Find matching opening '{' and closing '}' without crossing ';' or '}'
            open_line, end_line, header_text = cls._find_matching_brace(
                cleaned_lines, brace_tokens, idx, max_header_lines=8
            )
            if open_line == -1 or not header_text:
                idx += 1
                continue

            # Strip leading inline annotations before checking '(' / '=' / '->'
            header_no_ann = re.sub(r"^(?:@[\w.]+(?:\([^)]*\))?\s*)+", "", header_text).strip()
            paren_pos = header_no_ann.find("(")
            if paren_pos <= 0:
                idx += 1
                continue
            prefix_before_paren = header_no_ann[:paren_pos].strip()
            if "=" in prefix_before_paren or "->" in prefix_before_paren:
                idx += 1
                continue
            # Reject chained calls (e.g. `foo.bar()`) — identifier directly before '(' must not follow '.'
            if re.search(r"\.\s*[a-zA-Z_][\w]*$", prefix_before_paren):
                idx += 1
                continue

            m = cls._METHOD_DECL_RE.match(header_no_ann)
            if not m:
                idx += 1
                continue

            raw_name = m.group(1)
            short_name = raw_name.split("::")[-1]
            if short_name in cls._NON_METHOD_KEYWORDS:
                idx += 1
                continue

            # Also verify first token of declaration isn't a non-declaration keyword
            first_tok = prefix_before_paren.split()[0] if prefix_before_paren.split() else ""
            if first_tok in ("return", "throw", "new", "if", "for", "while", "switch", "catch", "else", "case"):
                idx += 1
                continue

            # Collect preceding Javadoc / comments / annotations (never crossing into previous method)
            doc_lines: List[str] = []
            c_idx = idx - 2
            while c_idx >= occupied_until:
                prev = lines[c_idx].strip()
                if prev.startswith(("*", "/*", "*/", "//", "@")):
                    doc_lines.insert(0, lines[c_idx])
                    c_idx -= 1
                else:
                    break
            docstring = "\n".join(doc_lines)
            start_l = (c_idx + 2) if doc_lines else idx

            enclosing_cls = ""
            if enclosing_scope is not None and enclosing_scope[4] != "namespace":
                enclosing_cls = enclosing_scope[3]
            elif "::" in raw_name:
                enclosing_cls = raw_name.split("::")[0]

            body = "\n".join(lines[start_l - 1 : end_line])
            structure.methods.append(
                CodeSymbol(
                    name=short_name,
                    kind="method" if enclosing_cls else "function",
                    signature=header_text,
                    start_line=start_l,
                    signature_line=idx,
                    end_line=end_line,
                    docstring=docstring,
                    enclosing_class=enclosing_cls,
                    body=body,
                )
            )
            # Advance past this method's closing brace (prevents inner lambdas/anonymous classes
            # from creating mislabelled duplicate chunks at the same level)
            occupied_until = end_line
            idx = end_line + 1

        # Build header context: Package, Imports, and First Class Declaration up to first method
        first_m_line = structure.methods[0].start_line if structure.methods else len(lines)
        first_m_line = max(1, min(first_m_line, 80))
        structure.header_context = "\n".join(lines[:first_m_line])

        return structure

    @classmethod
    def get_outline(cls, content: str, filename_or_ext: str = "", rel_path: str = "") -> str:
        """Generate a compact structural outline of classes, interfaces, and methods."""
        struct = cls.parse_text(content, filename_or_ext)
        display_path = rel_path or filename_or_ext or "File"

        lines = [
            f"=== OUTLINE: {display_path} ({struct.total_lines} lines, {struct.language.upper()}) ===",
        ]
        if struct.package:
            lines.append(f"Package: {struct.package}")

        if struct.classes:
            lines.append("Classes & Interfaces:")
            for c in struct.classes:
                lines.append(f"  [{c.kind.upper()}] Line {c.start_line}: {c.signature}")

        if struct.methods:
            lines.append(f"Methods & Functions ({len(struct.methods)} symbols):")
            for m in struct.methods:
                cls_pfx = f"{m.enclosing_class}." if m.enclosing_class else ""
                lines.append(f"  - Line {m.start_line:4d}-{m.end_line:4d}: {cls_pfx}{m.name}() -> {m.signature[:80]}")
        else:
            lines.append("(No distinct methods detected; use line range reading)")

        lines.append("\nTip: Use read_file with method='<name>' to read the complete function body without line limits.")
        return "\n".join(lines)

    @classmethod
    def extract_symbol(
        cls, content: str, filename_or_ext: str, symbol_name: str, rel_path: str = ""
    ) -> Optional[Dict[str, Any]]:
        """Extract a complete function/method/class by name with enclosing header context."""
        struct = cls.parse_text(content, filename_or_ext)
        display_path = rel_path or filename_or_ext or "File"
        target = symbol_name.strip().lower()

        # Check methods
        matched_methods = [
            m for m in struct.methods
            if m.name.lower() == target or f"{m.enclosing_class}.{m.name}".lower() == target
        ]

        if matched_methods:
            # If multiple overloads exist, present them all or the first one
            blocks = []
            for idx, m in enumerate(matched_methods, 1):
                overload_tag = f" [Overload {idx}/{len(matched_methods)}]" if len(matched_methods) > 1 else ""
                header = (
                    f"=== SYMBOL: {m.enclosing_class + '.' if m.enclosing_class else ''}{m.name} "
                    f"in {display_path} (Lines {m.start_line}-{m.end_line}){overload_tag} ==="
                )
                enclosing_note = f"// Enclosing: {struct.package + '.' if struct.package else ''}{m.enclosing_class}"
                blocks.append(f"{header}\n{enclosing_note}\n\n{m.body}")

            return {
                "ok": True,
                "symbol": matched_methods[0].name,
                "kind": "method",
                "start_line": matched_methods[0].start_line,
                "end_line": matched_methods[-1].end_line,
                "output": "\n\n" + ("=" * 70) + "\n\n".join(blocks),
            }

        # Check classes
        matched_classes = [c for c in struct.classes if c.name.lower() == target]
        if matched_classes:
            c = matched_classes[0]
            header = f"=== CLASS SYMBOL: {c.name} in {display_path} (Lines {c.start_line}-{c.end_line}) ==="
            return {
                "ok": True,
                "symbol": c.name,
                "kind": c.kind,
                "start_line": c.start_line,
                "end_line": c.end_line,
                "output": f"{header}\n\n{c.body[:8000]}",
            }

        return None

    @classmethod
    def snap_boundaries(
        cls, content: str, filename_or_ext: str, start_line: int, end_line: int, max_snap: int = 50
    ) -> Tuple[int, int, Optional[str]]:
        """
        Snap end_line forward if it cuts inside a method near its closing brace.
        Prevents chopping functions in half.
        """
        struct = cls.parse_text(content, filename_or_ext)
        actual_end = end_line
        note = None

        for m in struct.methods:
            # If end_line falls inside a method, and the remaining method lines <= max_snap
            if m.start_line <= end_line < m.end_line:
                remaining_in_method = m.end_line - end_line
                if remaining_in_method <= max_snap:
                    actual_end = m.end_line
                    note = f"[Smart Snap: Extended end_line {end_line} -> {actual_end} to complete {m.name}()]"
                    break

        return start_line, actual_end, note

    @classmethod
    def chunk_code_for_vector_db(
        cls,
        content: str,
        filename_or_ext: str,
        metadata_base: Dict[str, Any],
        max_chunk_chars: int = 3500,
    ) -> List[Dict[str, Any]]:
        """
        Slice source code into AST/Function-aware semantic chunks for ChromaDB.
        Each function is stored as a complete semantic chunk with file & class context.
        """
        struct = cls.parse_text(content, filename_or_ext)
        chunks: List[Dict[str, Any]] = []
        rel_path = metadata_base.get("rel_path", filename_or_ext)
        source_id = metadata_base.get("source_id", "source")

        project = str(metadata_base.get("project") or "aosp_aaos").strip().lower()
        aosp_ver = str(metadata_base.get("aosp_version") or "").strip().lower()
        api_lvl = metadata_base.get("api_level") or "N/A"
        branch = metadata_base.get("branch") or "main"
        ver_label = aosp_ver or "generic"

        # If no methods found (or non-code file), fallback to smart line chunking
        if not struct.methods:
            lines = content.splitlines()
            step = 100
            for i in range(0, len(lines), step):
                chunk_lines = lines[i : i + step]
                chunk_body = "\n".join(chunk_lines)
                if not chunk_body.strip():
                    continue
                part_num = (i // step) + 1
                doc_text = (
                    f"PROJECT: {project} | AOSP_VERSION: {ver_label} | API_LEVEL: {api_lvl}\n"
                    f"SOURCE: {metadata_base.get('source_name', source_id)}\n"
                    f"FILE: {rel_path} (Lines {i+1}-{min(len(lines), i+step)})\n\n"
                    f"{chunk_body}"
                )
                chunk_meta = dict(metadata_base)
                chunk_meta["project"] = project
                chunk_meta["aosp_version"] = aosp_ver
                chunk_meta["api_level"] = api_lvl if isinstance(api_lvl, int) else 0
                chunk_meta["chunk_type"] = "text_range"
                chunk_meta["start_line"] = i + 1
                chunk_meta["end_line"] = min(len(lines), i + step)
                clean_rel = rel_path.replace("/", "_").replace("\\", "_").replace(".", "_").replace("-", "_")
                chunk_id = f"skill_{source_id}_{clean_rel}_p{part_num}"
                chunks.append({"id": chunk_id, "document": doc_text, "metadata": chunk_meta})
            return chunks

        # Chunk 0: Class & Architecture Context
        class_summary_lines = []
        for c in struct.classes:
            class_summary_lines.append(f"Class: {c.signature}")
        method_names = [f"{m.name}()" for m in struct.methods[:30]]

        context_doc = (
            f"// ==============================================================================\n"
            f"// PROJECT: {project} | AOSP_VERSION: {ver_label} | API_LEVEL: {api_lvl} | BRANCH: {branch}\n"
            f"// SOURCE: {metadata_base.get('source_name', source_id)}\n"
            f"// FILE: {rel_path} (Total Lines: {struct.total_lines}, Language: {struct.language.upper()})\n"
            f"// PACKAGE: {struct.package}\n"
            f"// CLASSES: {', '.join(c.name for c in struct.classes)}\n"
            f"// KEY METHODS: {', '.join(method_names)}\n"
            f"// ==============================================================================\n\n"
            f"--- HEADER CONTEXT (Package, Imports & Declarations) ---\n"
            f"{struct.header_context}"
        )
        ctx_meta = dict(metadata_base)
        ctx_meta["chunk_type"] = "class_context"
        ctx_meta["symbol_name"] = "__class_context__"
        ctx_meta["project"] = project
        ctx_meta["aosp_version"] = aosp_ver
        ctx_meta["api_level"] = api_lvl if isinstance(api_lvl, int) else 0
        ctx_meta["branch"] = branch
        ctx_meta["start_line"] = 1
        ctx_meta["end_line"] = struct.methods[0].start_line - 1 if struct.methods else struct.total_lines
        clean_rel = rel_path.replace("/", "_").replace("\\", "_").replace(".", "_").replace("-", "_")
        chunks.append({
            "id": f"skill_{source_id}_{clean_rel}_context",
            "document": context_doc[:max_chunk_chars],
            "metadata": ctx_meta,
        })

        # Group consecutive tiny methods (< 350 chars, e.g. 2-4 line getters/setters) of the SAME class
        # on large files (>= 8 methods) into combined chunks (up to 1600 chars) to cut VectorDB size
        # and sync time by 35-55% without losing exact BM25s symbol recall.
        # Real methods (>= 350 chars) and small classes (< 8 methods) always stay 1-method-per-chunk.
        method_groups: List[List[CodeSymbol]] = []
        if len(struct.methods) >= 8:
            small_thresh = 350
            pack_limit = min(1600, max_chunk_chars - 500)
            cur_grp: List[CodeSymbol] = []
            cur_chars = 0
            for m in struct.methods:
                m_len = len(m.body or "")
                is_tiny = m_len < small_thresh
                if is_tiny and cur_grp and cur_grp[0].enclosing_class == m.enclosing_class and (cur_chars + m_len + 4) <= pack_limit:
                    cur_grp.append(m)
                    cur_chars += m_len + 4
                else:
                    if cur_grp:
                        method_groups.append(cur_grp)
                    if is_tiny:
                        cur_grp = [m]
                        cur_chars = m_len
                    else:
                        method_groups.append([m])
                        cur_grp = []
                        cur_chars = 0
            if cur_grp:
                method_groups.append(cur_grp)
        else:
            method_groups = [[m] for m in struct.methods]

        # Chunks 1..N: Each Method (or Coalesced Tiny-Method Group) as a Complete Semantic Block
        for idx, grp in enumerate(method_groups):
            first_m = grp[0]
            last_m = grp[-1]
            enclosing = first_m.enclosing_class
            if len(grp) == 1:
                m = first_m
                method_lbl = m.name
                sig_lbl = m.signature
                body_text = m.body
                doc_header_note = f"\n// Full Body of {enclosing + '.' if enclosing else ''}{m.name}:"
                docstring_txt = m.docstring.strip()[:300] if m.docstring else ""
            else:
                method_lbl = ", ".join(x.name for x in grp)
                sig_lbl = " | ".join(x.signature for x in grp)[:400]
                body_text = "\n\n".join(x.body for x in grp)
                doc_header_note = f"\n// Grouped small methods ({len(grp)}) of {enclosing or 'Global'}:"
                docstring_txt = ""

            doc_lines = [
                f"// ==============================================================================",
                f"// PROJECT: {project} | AOSP_VERSION: {ver_label} | API_LEVEL: {api_lvl} | BRANCH: {branch}",
                f"// SOURCE: {metadata_base.get('source_name', source_id)}",
                f"// FILE: {rel_path} (Lines {first_m.start_line}-{last_m.end_line})",
                f"// CLASS: {enclosing or 'Global'}",
                f"// METHOD: {method_lbl}",
                f"// SIGNATURE: {sig_lbl}",
                f"// ==============================================================================",
            ]
            if docstring_txt:
                doc_lines.append(f"DOCSTRING: {docstring_txt}")
            doc_lines.append(doc_header_note)
            doc_lines.append(body_text)

            full_method_doc = "\n".join(doc_lines)
            if len(full_method_doc) > max_chunk_chars:
                full_method_doc = full_method_doc[:max_chunk_chars]

            m_meta = dict(metadata_base)
            m_meta["chunk_type"] = "method_symbol"
            m_meta["symbol_name"] = first_m.name if len(grp) == 1 else method_lbl[:180]
            m_meta["symbol_kind"] = first_m.kind
            m_meta["enclosing_class"] = enclosing
            m_meta["project"] = project
            m_meta["aosp_version"] = aosp_ver
            m_meta["api_level"] = api_lvl if isinstance(api_lvl, int) else 0
            m_meta["branch"] = branch
            m_meta["start_line"] = first_m.start_line
            m_meta["end_line"] = last_m.end_line

            clean_mname = first_m.name.replace(".", "_").replace("<", "_").replace(">", "_")
            chunks.append({
                "id": f"skill_{source_id}_{clean_rel}_m_{idx}_{clean_mname}",
                "document": full_method_doc,
                "metadata": m_meta,
            })

        return chunks

    @classmethod
    def chunk_config_for_vector_db(
        cls,
        content: str,
        rel_path: str,
        metadata_base: Dict[str, Any],
        max_chunk_chars: int = 3500,
    ) -> List[Dict[str, Any]]:
        """Structure-aware chunker for AOSP build/config files (.bp, .xml, .rc, .mk, .te, .config, .json).

        Keeps chunks within ~3500 chars (~900-1000 tokens for bge-m3) so vector embeddings never
        silently truncate the lower half of large Android.bp or car_audio_configuration.xml files.
        """
        ext = os.path.splitext(rel_path)[1].lower()
        source_id = metadata_base.get("source_id", "unknown")
        project = metadata_base.get("project", "aosp_aaos")
        aosp_ver = metadata_base.get("aosp_version", "")
        ver_label = aosp_ver.upper() if aosp_ver else "GENERIC"
        api_lvl = metadata_base.get("api_level") or 0
        branch = metadata_base.get("branch") or ""
        clean_rel = rel_path.replace("/", "_").replace("\\", "_").replace(".", "_").replace("-", "_")
        lines = content.splitlines()
        total_lines = max(1, len(lines))

        def _make_chunk(idx: int, body: str, s_line: int, e_line: int, ctype: str, sym: str = "") -> Dict[str, Any]:
            sym_line = f"SYMBOL: {sym}\n" if sym else ""
            header = (
                f"PROJECT: {project} | AOSP_VERSION: {ver_label} | API_LEVEL: {api_lvl}\n"
                f"SOURCE: {metadata_base.get('source_name', source_id)}\n"
                f"FILE: {rel_path} (Lines {s_line}-{e_line})\n"
                f"{sym_line}\n"
            )
            doc_text = header + body
            if len(doc_text) > max_chunk_chars + 400:
                doc_text = doc_text[: max_chunk_chars + 400]
            meta = dict(metadata_base)
            meta["project"] = project
            meta["aosp_version"] = aosp_ver
            meta["api_level"] = api_lvl if isinstance(api_lvl, int) else 0
            meta["branch"] = branch
            meta["chunk_type"] = ctype
            meta["start_line"] = s_line
            meta["end_line"] = e_line
            if sym:
                meta["symbol_name"] = sym[:180]
            safe_sym = re.sub(r"[^a-zA-Z0-9_]+", "_", sym).strip("_")[:40] if sym else ""
            cid = f"skill_{source_id}_{clean_rel}_cfg_{idx}" + (f"_{safe_sym}" if safe_sym else "")
            return {"id": cid, "document": doc_text, "metadata": meta}

        # 1. Android.bp (Soong): split by top-level module blocks (`<type> { ... }`)
        if ext == ".bp":
            blocks: List[Tuple[int, int, str, str]] = []  # (start_line, end_line, symbol, text)
            mod_re = re.compile(r"^\s*([a-zA-Z0-9_]+)\s*\{")
            name_re = re.compile(r'\bname\s*:\s*"([^"]+)"')
            i = 0
            while i < len(lines):
                m = mod_re.match(lines[i])
                if not m:
                    i += 1
                    continue
                mod_type = m.group(1)
                start_i = i
                depth = 0
                j = i
                while j < len(lines):
                    depth += lines[j].count("{") - lines[j].count("}")
                    if depth <= 0:
                        break
                    j += 1
                end_i = min(len(lines) - 1, j)
                blk_text = "\n".join(lines[start_i : end_i + 1])
                nm = name_re.search(blk_text)
                sym = f"{nm.group(1)} ({mod_type})" if nm else mod_type
                blocks.append((start_i + 1, end_i + 1, sym, blk_text))
                i = end_i + 1
            if blocks and (len(content) > max_chunk_chars or len(blocks) >= 2):
                out: List[Dict[str, Any]] = []
                for idx, (sl, el, sym, txt) in enumerate(blocks):
                    out.append(_make_chunk(idx, txt, sl, el, "soong_module", sym))
                return out

        # 2. Android init .rc: split by top-level `service <name>` / `on <trigger>` sections
        if ext == ".rc" and len(content) > max_chunk_chars:
            rc_re = re.compile(r"^(service|on)\s+(.+)$")
            sections: List[Tuple[int, int, str, str]] = []
            cur_start = 0
            cur_sym = ""
            for idx_l, ln in enumerate(lines):
                m = rc_re.match(ln.strip())
                if m and not ln.startswith((" ", "\t")):
                    if idx_l > cur_start and cur_sym:
                        sections.append((cur_start + 1, idx_l, cur_sym, "\n".join(lines[cur_start:idx_l])))
                    cur_start = idx_l
                    cur_sym = f"{m.group(1)} {m.group(2).split()[0]}"
            if cur_sym and cur_start < len(lines):
                sections.append((cur_start + 1, len(lines), cur_sym, "\n".join(lines[cur_start:])))
            if len(sections) >= 2:
                return [_make_chunk(i, txt, sl, el, "init_rc_block", sym) for i, (sl, el, sym, txt) in enumerate(sections)]

        # 3. Small file: keep intact as 1 chunk
        if len(content) <= max_chunk_chars:
            return [_make_chunk(0, content, 1, total_lines, "config_file")]

        # 4. Large XML / .mk / .te / .config / .json: split cleanly on closing-tag or line boundaries
        close_tag_re = re.compile(r"</[a-zA-Z0-9_:\-]+>\s*$")
        chunks: List[Dict[str, Any]] = []
        buf: List[str] = []
        buf_chars = 0
        start_ln = 1
        ctype = "xml_block" if ext == ".xml" else "config_range"
        for ln_no, ln in enumerate(lines, 1):
            buf.append(ln)
            buf_chars += len(ln) + 1
            at_boundary = (
                bool(close_tag_re.search(ln))
                if ext == ".xml"
                else (not ln.strip())
            )
            if buf_chars >= max_chunk_chars or (buf_chars >= int(max_chunk_chars * 0.72) and at_boundary):
                chunks.append(_make_chunk(len(chunks), "\n".join(buf), start_ln, ln_no, ctype))
                buf = []
                buf_chars = 0
                start_ln = ln_no + 1
        if buf:
            chunks.append(_make_chunk(len(chunks), "\n".join(buf), start_ln, total_lines, ctype))
        return chunks
