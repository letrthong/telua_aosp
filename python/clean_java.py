# ==============================================================================
# Copyright (C) 2026 letrthong@gmail.com
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Created & Maintained by: letrthong@gmail.com
# Generated & Refactored by: Gemini 3.6 Pro (Google DeepMind)
# Licensed under the Apache License, Version 2.0
# ==============================================================================

import os
import re
import sys
import subprocess

def print_help():
    """Print CLI usage helper menu."""
    help_text = """
==============================================================================
Copyright (C) 2026 letrthong@gmail.com
Clean Code Whitespace Tool for Java/Android (clean_java.py)
==============================================================================

Description:
  Scans Java source files and enforces whitespace & Google/AOSP Java Style hygiene:
    1. Expands leading tabs (indentation) to 4 spaces per tab.
    2. Strips trailing whitespace & tabs from every line (CRLF -> LF).
    3. Trims trailing blank lines; the file ends with exactly one newline.
    4. Normalizes control-flow keyword spacing:
         if(x) -> if (x), if ( x ) -> if (x), catch ( Exception e ) -> catch (Exception e).
    5. Collapses runs of 2+ consecutive blank lines into a single blank line.
    6. Fixes common Google/AOSP Java Style violations (FIX_GOOGLE_JAVA_STYLE=1):
         - Inserts missing space before '{' (class A{ -> class A {, if (x){ -> if (x) {)
         - Inserts missing space after ',' (foo(a,b) -> foo(a, b))
         - Moves standalone '{' onto the end of the previous header line (K&R style)
         - Wraps braceless single-statement 'if (...)' and 'else' blocks in '{}' braces
  String literals and comments are never modified. Files that are already clean
  are skipped (not rewritten).

Config:
  config/const_clean_java.config (optional, bash-style KEY="VALUE") controls:
    ENSURE_TRAILING_NEWLINE, TAB_WIDTH, FIX_KEYWORD_PAREN_SPACING,
    COLLAPSE_BLANK_LINES, FIX_GOOGLE_JAVA_STYLE.
    Missing file/keys fall back to built-in defaults.

Usage:
  python clean_java.py [OPTION | FILE_PATH | DIR_PATH]

Options:
  --diff, --git-diff    (Default) Clean & auto-fix Java files in current Git commit (HEAD)
                        and working tree (modified/added/untracked).
  --all                 Recursively scan and clean ALL .java files in the current workspace.
  <file_path>           Clean & auto-fix a specific target .java file.
  <dir_path>            Recursively scan and clean ALL .java files inside the specified directory.
  -h, --help            Show this CLI help message and exit.

Examples:
  python clean_java.py --diff
  python clean_java.py Java_Android/examples/SingletonTemplate.java
  python clean_java.py Java_Android/examples/
  python clean_java.py --all
==============================================================================
"""
    print(help_text.strip())

# ------------------------------------------------------------------------------
# Settings: defaults below are overridden by config/const_clean_java.config
# (bash-style KEY="VALUE" lines, '#' comments). The config file is optional.
# ------------------------------------------------------------------------------
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_CLEAN_JAVA_CLI_CFG = os.path.normpath(
    os.path.join(SCRIPT_DIR, '..', 'config', 'cli', 'const_clean_java.config'))
_CLEAN_JAVA_LEGACY_CFG = os.path.normpath(
    os.path.join(SCRIPT_DIR, '..', 'config', 'const_clean_java.config'))
CLEAN_JAVA_CONFIG_FILE = (
    _CLEAN_JAVA_CLI_CFG if os.path.isfile(_CLEAN_JAVA_CLI_CFG) else _CLEAN_JAVA_LEGACY_CFG)

SETTINGS = {
    'ENSURE_TRAILING_NEWLINE': '1',    # 1 = file ends with exactly one newline
    'TAB_WIDTH': '4',                  # spaces per leading tab (indentation)
    'FIX_KEYWORD_PAREN_SPACING': '1',  # 1 = if(x) -> if (x), if ( x ) -> if (x)
    'COLLAPSE_BLANK_LINES': '1',       # 1 = 2+ blank lines -> one blank line
    'FIX_GOOGLE_JAVA_STYLE': '1',      # 1 = auto-fix '{' spacing, ',', K&R '{', and 'if/else' braces
    'ENABLE_GOOGLE_JAVA_FORMAT': '1',  # 1 = run google-java-format check in report
    'GOOGLE_JAVA_FORMAT_AOSP': '1',    # 1 = pass --aosp (4-space indentation)
    'GOOGLE_JAVA_FORMAT_JAR_URL': (
        'https://github.com/google/google-java-format/releases/download/'
        'v1.24.0/google-java-format-1.24.0-all-deps.jar'
    ),
    'GOOGLE_JAVA_FORMAT_REPO_URL': (
        'https://github.com/google/google-java-format/releases/download/'
        'v1.24.0/google-java-format-1.24.0-all-deps.jar'
    ),
}


def _load_clean_java_config(path=CLEAN_JAVA_CONFIG_FILE):
    """Merge KEY="VALUE" entries from const_clean_java.config into SETTINGS,
    then re-apply the module-level constants (TAB_WIDTH, ENSURE_TRAILING_NEWLINE,
    FIX_KEYWORD_PAREN_SPACING, COLLAPSE_BLANK_LINES, FIX_GOOGLE_JAVA_STYLE,
    ENABLE_GOOGLE_JAVA_FORMAT, GOOGLE_JAVA_FORMAT_AOSP, GOOGLE_JAVA_FORMAT_REPO_URL).

    Unknown keys, comments and blank lines are ignored; a missing or
    unreadable config file silently keeps the built-in defaults.
    """
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    key, _, value = line.partition('=')
                    key = key.strip()
                    value = value.strip().strip('"').strip("'").strip()
                    if key in SETTINGS and value:
                        SETTINGS[key] = value
        except OSError:
            pass  # fall back to built-in defaults
    _apply_settings()


def _apply_settings():
    """Derive the module-level constants from the merged SETTINGS dict."""
    global TAB_WIDTH, ENSURE_TRAILING_NEWLINE
    global FIX_KEYWORD_PAREN_SPACING, COLLAPSE_BLANK_LINES
    global FIX_GOOGLE_JAVA_STYLE
    global ENABLE_GOOGLE_JAVA_FORMAT, GOOGLE_JAVA_FORMAT_AOSP
    global GOOGLE_JAVA_FORMAT_REPO_URL
    TAB_WIDTH = int(SETTINGS['TAB_WIDTH'])
    ENSURE_TRAILING_NEWLINE = SETTINGS['ENSURE_TRAILING_NEWLINE'] == '1'
    FIX_KEYWORD_PAREN_SPACING = SETTINGS['FIX_KEYWORD_PAREN_SPACING'] == '1'
    COLLAPSE_BLANK_LINES = SETTINGS['COLLAPSE_BLANK_LINES'] == '1'
    FIX_GOOGLE_JAVA_STYLE = SETTINGS['FIX_GOOGLE_JAVA_STYLE'] == '1'
    ENABLE_GOOGLE_JAVA_FORMAT = SETTINGS['ENABLE_GOOGLE_JAVA_FORMAT'] == '1'
    GOOGLE_JAVA_FORMAT_AOSP = SETTINGS['GOOGLE_JAVA_FORMAT_AOSP'] == '1'
    GOOGLE_JAVA_FORMAT_REPO_URL = SETTINGS['GOOGLE_JAVA_FORMAT_REPO_URL']


_load_clean_java_config()
# Control-flow keywords whose header parentheses get normalized:
#   - exactly one space between the keyword and '(' (Google Java Style:
#     'if (' not 'if(')
#   - no redundant whitespace just after '(' or just before the matching
#     ')' ('if ( x )' -> 'if (x)')
# All of these are Java reserved words, so they can never be part of an
# identifier before '('.
KEYWORD_PAREN_RE = re.compile(
    r'\b(if|for|while|switch|catch|try|synchronized)([ \t]*)(\()')


def _expand_leading_tabs(line, tab_width=TAB_WIDTH):
    """Replace each leading tab (indentation) with `tab_width` spaces.

    Only the leading whitespace run is expanded, so literal tabs inside
    string literals or comment text are never modified.
    """
    out = []
    in_leading_ws = True
    for ch in line:
        if in_leading_ws:
            if ch == '\t':
                out.append(' ' * tab_width)
                continue
            if ch != ' ':
                in_leading_ws = False
        out.append(ch)
    return ''.join(out)


def _mask_non_code(line, in_block_comment):
    """Return a same-length copy of `line` where string/char literal contents
    and comments are replaced by spaces, so keyword regexes only see real
    code. `in_block_comment` carries the /* ... */ state across lines.
    """
    out = list(line)
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_block_comment:
            if ch == '*' and i + 1 < n and line[i + 1] == '/':
                in_block_comment = False
                i += 2
                continue
            out[i] = ' '
            i += 1
            continue
        if ch == '/' and i + 1 < n and line[i + 1] == '/':
            for j in range(i, n):
                out[j] = ' '
            break
        if ch == '/' and i + 1 < n and line[i + 1] == '*':
            out[i] = out[i + 1] = ' '
            in_block_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            quote = ch
            out[i] = ' '
            i += 1
            while i < n:
                if line[i] == '\\' and i + 1 < n:
                    out[i] = out[i + 1] = ' '
                    i += 2
                    continue
                out[i] = ' '
                if line[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        i += 1
    return ''.join(out), in_block_comment


def _find_matching_paren(masked, open_idx):
    """Return the index of the ')' matching the '(' at `open_idx` in the
    masked code text, or -1 when it is not on the same line (the condition
    continues on the next line). Parens inside string literals or comments
    are masked out, so they never affect the depth count.
    """
    depth = 0
    for i in range(open_idx, len(masked)):
        ch = masked[i]
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i
    return -1


def _strip_paren_edge_whitespace(text, masked, start, end):
    """Within text[start:end] (a balanced, single-line code region), remove
    whitespace directly after every '(' and directly before every ')'.
    Parens are located through `masked`, so string literals and comments
    are never modified.
    """
    out = []
    i = start
    while i < end:
        mc = masked[i]
        if mc == '(':
            out.append(text[i])
            i += 1
            while i < end and text[i] in ' \t':
                i += 1
        elif mc == ')':
            while out and out[-1] in ' \t':
                out.pop()
            out.append(text[i])
            i += 1
        else:
            out.append(text[i])
            i += 1
    return ''.join(out)


def _fix_keyword_paren_spacing(line, in_block_comment):
    """Normalize spacing of control-flow headers on one line:
      - exactly one space between keyword and '('  (if(x)    -> if (x))
      - no whitespace after '(' / before ')'       (if ( x ) -> if (x))
    e.g. 'if ( contextId == INVALID )' -> 'if (contextId == INVALID)'.
    String literals and comments are never modified. Conditions that close
    on a later line are left untouched (only the keyword gap is fixed).
    Returns (fixed_line, in_block_comment, changed).
    """
    masked, in_block_comment = _mask_non_code(line, in_block_comment)
    if not KEYWORD_PAREN_RE.search(masked):
        return line, in_block_comment, False

    out = []
    prev = 0
    changed = False
    for m in KEYWORD_PAREN_RE.finditer(masked):
        kw_end = m.end(1)
        open_idx = m.start(3)
        if open_idx < prev:
            continue  # keyword sits inside an already normalized region
        gap = line[kw_end:open_idx]
        out.append(line[prev:kw_end])
        if gap != ' ':
            out.append(' ')
            changed = True
        else:
            out.append(gap)
        close_idx = _find_matching_paren(masked, open_idx)
        if close_idx == -1:
            # Condition closes on a later line: keep the remainder as-is.
            out.append(line[open_idx:])
            prev = len(line)
            break
        segment = line[open_idx:close_idx + 1]
        fixed = _strip_paren_edge_whitespace(
            line, masked, open_idx, close_idx + 1)
        out.append(fixed)
        if fixed != segment:
            changed = True
        prev = close_idx + 1
    out.append(line[prev:])
    return ''.join(out), in_block_comment, changed


def _fix_style_spacing_on_line(line, in_block_comment):
    """Fix single-line Google/AOSP Java Style spacing issues outside strings
    and comments:
      - Insert missing space before '{' on declarations and control headers
        ('class Foo{' -> 'class Foo {', 'if (x){' -> 'if (x) {'), while
        keeping array initializers ('new int[]{1, 2}') untouched.
      - Insert missing space after '}' before 'else'/'catch'/'finally'
        ('}else{' -> '} else {').
      - Insert missing space after ',' ('foo(a,b)' -> 'foo(a, b)').
    Returns (fixed_line, in_block_comment, changed).
    """
    masked, in_block_comment = _mask_non_code(line, in_block_comment)
    n = len(line)
    out = []
    changed = False
    for i in range(n):
        ch = line[i]
        mc = masked[i]
        # Inside string/char literal or comment: preserve verbatim
        if mc == ' ' and ch != ' ':
            out.append(ch)
            continue
        if mc == '{' and i > 0:
            prev_mc = masked[i - 1]
            is_array_init = (i >= 2 and masked[i - 2:i] == '[]')
            if prev_mc in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_)]>' and not is_array_init:
                out.append(' ')
                changed = True
            out.append(ch)
            continue
        if mc == '}' and i + 1 < n and re.match(r'^(else|catch|finally)\b', masked[i + 1:]):
            out.append(ch)
            out.append(' ')
            changed = True
            continue
        if mc == ',' and i + 1 < n and line[i + 1] not in (' ', '\t'):
            out.append(ch)
            out.append(' ')
            changed = True
            continue
        out.append(ch)
    return ''.join(out), in_block_comment, changed


def _fix_standalone_open_brace(lines):
    """Move a standalone '{' on its own line onto the end of the preceding
    declaration or control-flow header line (K&R style, Google Java Style §4.1.2).
    """
    masked_lines = []
    in_block = False
    for line in lines:
        m, in_block = _mask_non_code(line, in_block)
        masked_lines.append(m)

    out = []
    out_masked = []
    for i, line in enumerate(lines):
        masked = masked_lines[i]
        if (masked.strip() == '{'
                and line.strip() == '{'
                and out
                and out_masked[-1].strip()
                and not out_masked[-1].rstrip().endswith((';', '{', '}', ',', ':'))
                and out[-1].rstrip() == out_masked[-1].rstrip()):
            out[-1] = out[-1].rstrip() + ' {'
            out_masked[-1] = out_masked[-1].rstrip() + ' {'
            continue
        out.append(line)
        out_masked.append(masked)
    return out


def _fix_missing_braces(lines, tab_width=TAB_WIDTH):
    """Auto-insert '{}' braces for braceless single-statement 'if (...)' and
    'else' blocks (Google Java Style §4.1.1).

    Handles:
      - Single-line: 'if (cond) stmt;'      -> 'if (cond) {\\n    stmt;\\n}'
      - Single-line: 'else stmt;'           -> 'else {\\n    stmt;\\n}'
      - Two-line:    'if (cond)\\n    stmt;' -> 'if (cond) {\\n    stmt;\\n}'
      - Two-line:    'else\\n    stmt;'      -> 'else {\\n    stmt;\\n}'
    Already-braced statements ('if (x) { ... }') are left untouched.
    """
    lines = list(lines)
    masked_lines = []
    in_block = False
    for line in lines:
        m, in_block = _mask_non_code(line, in_block)
        masked_lines.append(m)

    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        masked = masked_lines[i]
        stripped_masked = masked.lstrip(' ')
        indent_len = len(masked) - len(stripped_masked)
        indent = ' ' * indent_len
        body_indent = ' ' * (indent_len + tab_width)

        # Case 1: line starts with 'if (' or '} else if (' or 'else if ('
        m_if = re.match(r'^((?:\}\s*)?(?:else\s+)?if\s*\()', stripped_masked)
        if m_if:
            open_idx = indent_len + m_if.end(1) - 1
            close_idx = _find_matching_paren(masked, open_idx)
            if close_idx != -1:
                after_masked = masked[close_idx + 1:].strip()
                after_raw = line[close_idx + 1:].strip()
                header_raw = line[:close_idx + 1].rstrip()
                # 1a. Single-line 'if (cond) stmt;'
                if (after_masked
                        and not after_masked.startswith('{')
                        and after_masked.endswith(';')
                        and after_masked != ';'
                        and after_masked.count(';') == 1):
                    out.append(f"{header_raw} {{")
                    out.append(f"{body_indent}{after_raw}")
                    if (i + 1 < n
                            and len(masked_lines[i + 1]) - len(masked_lines[i + 1].lstrip(' ')) == indent_len
                            and re.match(r'^else\b', masked_lines[i + 1].lstrip(' '))):
                        lines[i + 1] = f"{indent}}} {lines[i + 1].lstrip(' ')}"
                        masked_lines[i + 1] = f"{indent}}} {masked_lines[i + 1].lstrip(' ')}"
                    else:
                        out.append(f"{indent}}}")
                    i += 1
                    continue
                # 1b. Two-line 'if (cond)\n    stmt;'
                if (not after_masked
                        and line.rstrip() == masked.rstrip()
                        and i + 1 < n):
                    next_masked = masked_lines[i + 1].strip()
                    next_raw = lines[i + 1].strip()
                    if (next_masked
                            and not next_masked.startswith('{')
                            and next_masked.endswith(';')
                            and next_masked != ';'
                            and next_masked.count(';') == 1
                            and not re.match(r'^(if|for|while|switch|try)\b', next_masked)):
                        out.append(f"{header_raw} {{")
                        out.append(f"{body_indent}{next_raw}")
                        if (i + 2 < n
                                and len(masked_lines[i + 2]) - len(masked_lines[i + 2].lstrip(' ')) == indent_len
                                and re.match(r'^else\b', masked_lines[i + 2].lstrip(' '))):
                            lines[i + 2] = f"{indent}}} {lines[i + 2].lstrip(' ')}"
                            masked_lines[i + 2] = f"{indent}}} {masked_lines[i + 2].lstrip(' ')}"
                        else:
                            out.append(f"{indent}}}")
                        i += 2
                        continue

        # Case 2: line starts with 'else' or '} else' (and NOT 'else if')
        m_else = re.match(r'^((?:\}\s*)?else)\b(?!\s*if\b)', stripped_masked)
        if m_else:
            else_end = indent_len + m_else.end(1)
            after_masked = masked[else_end:].strip()
            after_raw = line[else_end:].strip()
            header_raw = line[:else_end].rstrip()
            # 2a. Single-line 'else stmt;'
            if (after_masked
                    and not after_masked.startswith('{')
                    and after_masked.endswith(';')
                    and after_masked != ';'
                    and after_masked.count(';') == 1):
                out.append(f"{header_raw} {{")
                out.append(f"{body_indent}{after_raw}")
                out.append(f"{indent}}}")
                i += 1
                continue
            # 2b. Two-line 'else\n    stmt;'
            if (not after_masked
                    and line.rstrip() == masked.rstrip()
                    and i + 1 < n):
                next_masked = masked_lines[i + 1].strip()
                next_raw = lines[i + 1].strip()
                if (next_masked
                        and not next_masked.startswith('{')
                        and next_masked.endswith(';')
                        and next_masked != ';'
                        and next_masked.count(';') == 1
                        and not re.match(r'^(if|for|while|switch|try)\b', next_masked)):
                    out.append(f"{header_raw} {{")
                    out.append(f"{body_indent}{next_raw}")
                    out.append(f"{indent}}}")
                    i += 2
                    continue

        out.append(line)
        i += 1
    return out


def clean_whitespace_in_file(file_path):
    """Clean one Java file in place:
      1. Expand leading tabs (indentation) to 4 spaces.
      2. Strip trailing whitespace/tabs from every line (CRLF -> LF).
      3. Trim trailing blank lines so the file ends with exactly one newline.
      4. Normalize control-flow header spacing: one space between keyword
         and '(' (if(x) -> if (x)) and no redundant whitespace inside the
         parentheses (if ( x ) -> if (x)); strings & comments untouched.
      5. Fix Google/AOSP Java Style spacing & braces (when FIX_GOOGLE_JAVA_STYLE=1):
         space before '{', space after ',', K&R '{' placement, and '{}' braces
         on single-statement 'if'/'else' blocks.
      6. Collapse runs of 2+ consecutive blank lines into a single blank line.
    Every step honours config/const_clean_java.config (built-in defaults
    apply when the file or a key is missing).
    Returns True when the file was modified, False when unchanged or on error.
    """
    if not os.path.exists(file_path):
        print(f"Error: File '{file_path}' does not exist.")
        return False
    try:
        with open(file_path, 'r', encoding='utf-8', newline='') as f:
            raw = f.read()

        # Split on '\n' only; rstrip() below also drops any '\r' (CRLF -> LF).
        cleaned_parts = []
        in_block_comment = False
        for part in raw.split('\n'):
            expanded = _expand_leading_tabs(part, TAB_WIDTH).rstrip()
            line_in_block = in_block_comment
            if FIX_KEYWORD_PAREN_SPACING:
                expanded, in_block_comment, _ = _fix_keyword_paren_spacing(
                    expanded, line_in_block)
            if FIX_GOOGLE_JAVA_STYLE:
                expanded, in_block_comment, _ = _fix_style_spacing_on_line(
                    expanded, line_in_block)
            if not FIX_KEYWORD_PAREN_SPACING and not FIX_GOOGLE_JAVA_STYLE:
                _, in_block_comment = _mask_non_code(expanded, line_in_block)
            cleaned_parts.append(expanded)

        if FIX_GOOGLE_JAVA_STYLE:
            cleaned_parts = _fix_standalone_open_brace(cleaned_parts)
            cleaned_parts = _fix_missing_braces(cleaned_parts, TAB_WIDTH)

        if COLLAPSE_BLANK_LINES:
            # Collapse runs of 2+ blank lines into a single blank line.
            compacted = []
            prev_blank = False
            for part in cleaned_parts:
                if part == '':
                    if prev_blank:
                        continue  # drop 2nd/3rd/... blank line of the run
                    prev_blank = True
                else:
                    prev_blank = False
                compacted.append(part)
            cleaned_parts = compacted

        if ENSURE_TRAILING_NEWLINE:
            # Trim trailing blank lines: file must end with exactly one newline.
            while cleaned_parts and cleaned_parts[-1] == '':
                cleaned_parts.pop()

        cleaned = '\n'.join(cleaned_parts)
        if cleaned and ENSURE_TRAILING_NEWLINE:
            cleaned += '\n'

        if cleaned == raw:
            return False  # already clean; skip write to preserve mtime

        with open(file_path, 'w', encoding='utf-8', newline='') as f:
            f.write(cleaned)

        print(f"Processed: {file_path}")
        return True
    except Exception as e:
        print(f"Error processing file {file_path}: {e}")
        return False

def get_git_modified_java_files():
    """Fetch .java files from current Git working tree (modified/added/untracked)
    and current Git commit (HEAD)."""
    modified_files = set()
    try:
        top_dir = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return []

    def _add_git_path(rel_path):
        rel_path = rel_path.strip().strip('"')
        if not rel_path.endswith(".java"):
            return
        candidate = os.path.normpath(os.path.join(top_dir, rel_path))
        if os.path.isfile(candidate):
            try:
                rel_to_cwd = os.path.relpath(candidate, os.getcwd())
            except ValueError:
                rel_to_cwd = candidate
            modified_files.add(rel_to_cwd)
        elif os.path.isfile(rel_path):
            modified_files.add(rel_path)

    try:
        # 1. Staged and unstaged modified/added files relative to HEAD
        diff_output = subprocess.check_output(
            ["git", "diff", "HEAD", "--name-only", "--diff-filter=ACMRT"],
            text=True, stderr=subprocess.DEVNULL
        )
        for line in diff_output.splitlines():
            _add_git_path(line)

        # 2. Untracked files
        status_output = subprocess.check_output(
            ["git", "status", "--porcelain"],
            text=True, stderr=subprocess.DEVNULL
        )
        for line in status_output.splitlines():
            line = line.strip()
            if line.startswith("??"):
                _add_git_path(line[3:])

        # 3. Files in the current Git commit (HEAD)
        head_output = subprocess.check_output(
            ["git", "show", "--pretty=format:", "--name-only",
             "--diff-filter=ACMRT", "HEAD"],
            text=True, stderr=subprocess.DEVNULL
        )
        for line in head_output.splitlines():
            _add_git_path(line)
    except Exception:
        pass
    return sorted(list(modified_files))

def clean_java_files_in_directory(root_dir):
    """Recursively scan the directory to find and process all .java files."""
    count = 0
    for dirpath, _, filenames in os.walk(root_dir):
        for filename in filenames:
            if filename.endswith('.java'):
                file_path = os.path.join(dirpath, filename)
                if clean_whitespace_in_file(file_path):
                    count += 1
    print(f"\nDone! Cleaned whitespace for a total of {count} Java file(s).")

if __name__ == "__main__":
    if len(sys.argv) > 1:
        arg = sys.argv[1]
        if arg in ["-h", "--help", "help"]:
            print_help()
        elif arg in ["--diff", "--git-diff"]:
            files = get_git_modified_java_files()
            print(f"Git Diff Mode: Found {len(files)} modified .java file(s).")
            changed = sum(1 for f in files if clean_whitespace_in_file(f))
            print(f"\nDone! Cleaned whitespace for {changed} Git modified Java file(s).")
        elif arg == "--all":
            target_directory = "."
            print(f"Full Scan Mode: Scanning directory: {os.path.abspath(target_directory)}")
            clean_java_files_in_directory(target_directory)
        elif os.path.isfile(arg):
            clean_whitespace_in_file(arg)
        elif os.path.isdir(arg):
            print(f"Scanning directory: {os.path.abspath(arg)}")
            clean_java_files_in_directory(arg)
        else:
            print(f"Error: '{arg}' is not a valid option, file, or directory!")
            print("Use 'python clean_java.py --help' to view available commands.")
    else:
        # Default behavior: Clean git diff modified files if present, otherwise clean git diff
        files = get_git_modified_java_files()
        if files:
            print(f"Git Diff Mode (Default): Found {len(files)} modified .java file(s).")
            changed = sum(1 for f in files if clean_whitespace_in_file(f))
            print(f"\nDone! Cleaned whitespace for {changed} Git modified Java file(s).")
        else:
            print("No Git modified .java files found. Use 'python clean_java.py --help' for usage options.")