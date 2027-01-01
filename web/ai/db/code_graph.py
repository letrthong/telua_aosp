"""Per-shard SQLite Code Graph (Call / Dependency / Inheritance Graph) for Telua AI & Visual Code.

Thin facade that re-exports the public Code Graph API from cohesive sub-modules:
  - code_graph_common.py  : Logger and shared constants
  - code_graph_schema.py  : _SCHEMA_VERSION, _init_schema
  - code_graph_scanner.py : Text-only source masker & declaration/brace scanner
  - code_graph_extract.py : Python AST & brace-language extractors, extract_file_graph
  - code_graph_indexer.py : File walk & incremental SQLite indexer
  - code_graph_query.py   : Shard lookup, definitions, callers, callees, inheritance
  - code_graph_render.py  : Markdown output formatting
  - code_graph_sync.py    : Sync lock/state, status, post-BM25 sync

Storage layout (alongside `chroma.sqlite3` and `bm25s/`):
  <db_dir>/shards/<project>__<aosp_version>/code_graph.db
"""

from __future__ import annotations

from .code_graph_common import (  # noqa: F401
    CODE_GRAPH_EXTENSIONS,
    _CONTROL_KEYWORDS,
    _GENERIC_METHOD_NAMES,
    _GRAPH_SYNC_LOCK,
    _GRAPH_SYNC_STATE,
    _PRIMITIVE_TYPES,
    _SKIP_DIR_NAMES,
    _cg_logger,
)
from .code_graph_extract import (  # noqa: F401
    _CALL_RE,
    _CPP_FUNC_RE,
    _IMPORT_RE,
    _JAVA_CLASS_RE,
    _JAVA_DECL_RE,
    _JAVA_FIELD_RE,
    _JAVA_METHOD_RE,
    _JS_FUNC_RE,
    _KT_FUN_RE,
    _extract_brace_lang_graph,
    _extract_python_graph,
    _strip_strings_and_comments,
    extract_file_graph,
)
from .code_graph_indexer import (  # noqa: F401
    _iter_code_files,
    index_directory_to_code_graph,
)
from .code_graph_query import (  # noqa: F401
    _resolve_shard_dbs,
    lookup_code_graph_for_location,
    query_code_graph,
)
from .code_graph_render import (  # noqa: F401
    format_code_graph_markdown,
)
from .code_graph_schema import (  # noqa: F401
    _SCHEMA_VERSION,
    _init_schema,
)
from .code_graph_sync import (  # noqa: F401
    get_code_graph_status,
    sync_code_graph_after_bm25,
)

__all__ = [
    "CODE_GRAPH_EXTENSIONS",
    "extract_file_graph",
    "format_code_graph_markdown",
    "get_code_graph_status",
    "index_directory_to_code_graph",
    "lookup_code_graph_for_location",
    "query_code_graph",
    "sync_code_graph_after_bm25",
]
