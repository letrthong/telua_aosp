"""Modular MCP & Knowledge-Source helpers extracted from telua_mcp_skill.py."""

from .aosp_detect import detect_aosp_version_from_path
from .aosp_discovery import _estimate_indexable_dir_size, discover_aosp_subfolders
from .disk_and_purge import (
    get_vectordb_disk_usage,
    prune_unused_vectordb_shards,
    purge_removed_sources,
    serialize_mcp_source,
)
from .folder_tree import _adaptive_split_folder_tree, list_source_subfolders
from .scheduler import start_mcp_background_scheduler, stop_mcp_background_scheduler
from .sync_engine import _run_sync_pipeline

__all__ = [
    "detect_aosp_version_from_path",
    "_estimate_indexable_dir_size",
    "discover_aosp_subfolders",
    "get_vectordb_disk_usage",
    "prune_unused_vectordb_shards",
    "purge_removed_sources",
    "serialize_mcp_source",
    "_adaptive_split_folder_tree",
    "list_source_subfolders",
    "start_mcp_background_scheduler",
    "stop_mcp_background_scheduler",
    "_run_sync_pipeline",
]
