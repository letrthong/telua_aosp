"""Sphinx template catalog and UML/Mermaid directive classifiers for Telua Docs tab."""

import re
import textwrap
from pathlib import Path
from typing import Dict, List, Optional


def _classify_uml_diagram(code: str) -> str:
    """Classify a PlantUML block body into a diagram kind (sequence, block, class, activity, state, etc.)."""
    low = code.lower()
    if any(k in low for k in ("participant ", "actor ", "autonumber", "->", "-->")) and not any(
        k in low for k in ("component ", "package ", "node ", "rectangle ", "class ", "interface ")
    ):
        return "sequence"
    if any(k in low for k in ("component ", "package ", "node ", "rectangle ", "cloud ", "database ", "frame ")):
        return "block"
    if any(k in low for k in ("class ", "interface ", "abstract class ", "enum ")):
        return "class"
    if any(k in low for k in ("[*] -->", "state ")):
        return "state"
    if any(k in low for k in ("start\n", ": ", "if (", "endif", "stop")):
        return "activity"
    return "uml"


def _classify_mermaid_diagram(code: str) -> str:
    """Classify a Mermaid block body into a diagram kind."""
    for ln in code.splitlines():
        s = ln.strip().lower()
        if not s or s.startswith("%%"):
            continue
        if s.startswith("sequencediagram"):
            return "sequence"
        if s.startswith(("flowchart", "graph ", "block-beta")):
            return "block"
        if s.startswith("classdiagram"):
            return "class"
        if s.startswith("statediagram"):
            return "state"
        if s.startswith("erdiagram"):
            return "er"
        if s.startswith("gantt"):
            return "gantt"
        if s.startswith("xychart"):
            return "xychart"
        break
    return "mermaid"


def _extract_rst_directive_blocks(rst_text: str) -> List[Dict]:
    """Extract .. uml::, .. plantuml::, .. mermaid::, .. list-table::, and admonition blocks from RST."""
    blocks: List[Dict] = []
    pattern = re.compile(
        r"^\.\.\s+(uml|plantuml|mermaid|list-table|note|tip|warning|toctree)::(.*?)\n((?:[ \t]+.*\n|\n)*)",
        re.MULTILINE,
    )
    for m in pattern.finditer(rst_text):
        directive = m.group(1).strip().lower()
        arg = m.group(2).strip()
        body = textwrap.dedent(m.group(3)).strip()
        if not body:
            continue
        raw_snippet = m.group(0).strip()
        if directive in ("uml", "plantuml"):
            sub_kind = _classify_uml_diagram(body)
            category = "uml"
        elif directive == "mermaid":
            sub_kind = _classify_mermaid_diagram(body)
            category = "mermaid"
        elif directive == "list-table":
            sub_kind = "table"
            category = "table"
        elif directive == "toctree":
            sub_kind = "toctree"
            category = "toctree"
        else:
            sub_kind = directive
            category = "admonition"
        blocks.append({
            "directive": f".. {directive}::",
            "category": category,
            "diagram_kind": sub_kind,
            "argument": arg,
            "snippet": raw_snippet,
            "body": body,
        })
    return blocks


def extract_sphinx_templates_catalog(
    root: Optional[Path] = None,
    template_name: str = "",
    kind: str = "all",
    max_examples: int = 12,
) -> Dict:
    """Scan sphinx/templates and return supported directives, rules, template metadata, and diagram examples.

    Supports filtering by:
      - template_name: 'architecture', 'basic', 'api', 'minimal', or '' (all)
      - kind: 'all', 'uml', 'plantuml', 'mermaid', 'sequence', 'block', 'class', 'state', 'table', 'admonition'
    """
    if root is None:
        root = Path(__file__).resolve().parent.parent
    templates_root = (root / "sphinx" / "templates").resolve()
    tpl_filter = (template_name or "").strip().lower()
    kind_filter = (kind or "all").strip().lower()
    if kind_filter == "plantuml":
        kind_filter = "uml"
    limit = max(1, min(int(max_examples or 12), 50))

    templates_info: List[Dict] = []
    examples: List[Dict] = []

    if templates_root.is_dir():
        for tpl_dir in sorted(templates_root.iterdir(), key=lambda p: p.name.lower()):
            if not tpl_dir.is_dir() or tpl_dir.name.startswith("."):
                continue
            if tpl_filter and tpl_dir.name.lower() != tpl_filter:
                continue

            rst_files = [
                p for p in sorted(tpl_dir.rglob("*.rst"))
                if p.is_file() and not any(part in ("_build", ".staging", ".git") for part in p.parts)
            ]

            extensions: List[str] = []
            mermaid_version = ""
            conf_path = tpl_dir / "conf.py"
            if conf_path.is_file():
                try:
                    conf_txt = conf_path.read_text(encoding="utf-8", errors="replace")
                    extensions = re.findall(r"'(sphinxcontrib\.[a-zA-Z0-9_]+|sphinx_[a-zA-Z0-9_]+)'", conf_txt)
                    mv = re.search(r"mermaid_version\s*=\s*['\"]([^'\"]+)['\"]", conf_txt)
                    if mv:
                        mermaid_version = mv.group(1)
                except OSError:
                    pass

            templates_info.append({
                "name": tpl_dir.name,
                "path": tpl_dir.as_posix(),
                "rst_count": len(rst_files),
                "has_conf_py": conf_path.is_file(),
                "has_metadata_json": (tpl_dir / "metadata.json").is_file(),
                "extensions": sorted(set(extensions)),
                "mermaid_version": mermaid_version,
                "files": [p.relative_to(tpl_dir).as_posix() for p in rst_files[:40]],
            })

            for rst_p in rst_files:
                try:
                    content = rst_p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                rel_from_root = rst_p.relative_to(root).as_posix()
                for blk in _extract_rst_directive_blocks(content):
                    cat = blk["category"]
                    dk = blk["diagram_kind"]
                    matched = (
                        kind_filter in ("", "all")
                        or kind_filter == cat
                        or kind_filter == dk
                        or (kind_filter == "diagram" and cat in ("uml", "mermaid"))
                    )
                    if not matched:
                        continue
                    examples.append({
                        "template": tpl_dir.name,
                        "source_file": rel_from_root,
                        "directive": blk["directive"],
                        "category": cat,
                        "diagram_kind": dk,
                        "snippet": blk["snippet"],
                    })

    # Canonical built-in PlantUML / Mermaid snippets for quick reference
    canonical_snippets = {
        "plantuml_sequence": (
            ".. uml::\n\n"
            "   @startuml\n"
            "   autonumber\n"
            "   actor User\n"
            "   participant \"Frontend\" as UI\n"
            "   participant \"Backend\" as API\n"
            "   database \"Database\" as DB\n\n"
            "   User -> UI : Submit Action / Request\n"
            "   activate UI\n"
            "   UI -> API : API Call\n"
            "   activate API\n"
            "   API -> DB : Query\n"
            "   activate DB\n"
            "   DB --> API : Result\n"
            "   deactivate DB\n"
            "   API --> UI : Response\n"
            "   deactivate API\n"
            "   UI --> User : Render Result\n"
            "   deactivate UI\n"
            "   @enduml"
        ),
        "plantuml_block": (
            ".. uml::\n\n"
            "   @startuml\n"
            "   title System Block Architecture\n"
            "   left to right direction\n"
            "   package \"Application Layer\" {\n"
            "     component \"ClientManager\" as CM\n"
            "   }\n"
            "   package \"Service Layer\" {\n"
            "     component \"CoreService\" as CS\n"
            "     component \"PolicyService\" as PS\n"
            "   }\n"
            "   package \"HAL Layer\" {\n"
            "     component \"ISystemControl HAL\" as HAL\n"
            "   }\n"
            "   CM --> CS : AIDL IPC\n"
            "   CS --> PS : Policy Eval\n"
            "   CS --> HAL : Control / State\n"
            "   @enduml"
        ),
        "mermaid_sequence": (
            ".. mermaid::\n\n"
            "   sequenceDiagram\n"
            "       autonumber\n"
            "       actor User\n"
            "       participant App as Client App\n"
            "       participant Svc as CoreService\n"
            "       User->>App: Start Action\n"
            "       App->>Svc: requestSession()\n"
            "       Svc-->>App: SESSION_REQUEST_GRANTED"
        ),
        "mermaid_block": (
            ".. mermaid::\n\n"
            "   flowchart LR\n"
            "       A[Client App] --> B[CoreService]\n"
            "       B --> C[PolicyService]\n"
            "       B --> D[System HAL]"
        ),
    }

    supported_directives = [
        {
            "directive": ".. uml::",
            "engine": "PlantUML (sphinxcontrib.plantuml -> svg_img)",
            "supported_kinds": ["sequence", "block (component/package/rectangle)", "class", "state", "activity"],
            "notes": "Wrap diagram body strictly in @startuml ... @enduml. Do NOT place :caption: directly under .. uml::.",
        },
        {
            "directive": ".. mermaid::",
            "engine": "Mermaid.js 10.9.3 (sphinxcontrib.mermaid)",
            "supported_kinds": ["sequenceDiagram", "flowchart / graph", "classDiagram", "stateDiagram-v2", "erDiagram", "gantt", "xychart-beta"],
            "notes": "Preferred for interactive zoom/pan architecture diagrams in Sphinx HTML.",
        },
        {
            "directive": ".. list-table::",
            "engine": "docutils / Sphinx",
            "supported_kinds": ["table"],
            "notes": "Use :widths: and :header-rows: 1 for structured matrices and review tables.",
        },
        {
            "directive": ".. note:: / .. tip:: / .. warning::",
            "engine": "docutils / Sphinx",
            "supported_kinds": ["admonition"],
            "notes": "Use for callouts, constraints, and warnings.",
        },
    ]

    rules = [
        "Always use `.. uml::` (with `@startuml` ... `@enduml`) instead of `.. code-block:: text` for PlantUML sequence/block/activity diagrams.",
        "NEVER put `:caption:` directly underneath `.. uml::` (causes syntax/rendering conflicts with sphinxcontrib-plantuml); use an RST heading above or `title <Name>` inside `@startuml`.",
        "Supported Mermaid version in templates is 10.9.3 (`sequenceDiagram`, `flowchart`, `graph TB/LR`, `classDiagram`, `stateDiagram-v2`, `erDiagram`, `xychart-beta`).",
        "After creating a new `.rst` file (e.g. `review/cl_<id>.rst`), register it in the parent `index.rst` `.. toctree::`.",
    ]

    # Prioritize diverse examples (uml sequence, uml block, mermaid sequence, mermaid block)
    seen_keys = set()
    curated: List[Dict] = []
    for ex in examples:
        key = (ex["template"], ex["category"], ex["diagram_kind"], ex["source_file"])
        if key in seen_keys:
            continue
        seen_keys.add(key)
        curated.append(ex)
        if len(curated) >= limit:
            break

    return {
        "templates_dir": templates_root.as_posix(),
        "templates": templates_info,
        "supported_directives": supported_directives,
        "rules": rules,
        "canonical_snippets": canonical_snippets,
        "examples": curated,
        "total_matching_blocks": len(examples),
    }
