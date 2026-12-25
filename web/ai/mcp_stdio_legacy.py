#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# ==============================================================================
# web/ai/mcp_stdio_legacy.py — Legacy JSON-RPC 2.0 stdio MCP skill server loop
# (extracted from telua_mcp_skill.py; re-exported there for backward compat).
# ==============================================================================

import json
import sys


def run_mcp_stdio_server():
    """Run Model Context Protocol (MCP) server over standard I/O (JSON-RPC 2.0)."""
    try:
        from .telua_mcp_skill import get_skill_content, scan_skills, sync_skills_to_chroma
    except ImportError:
        from telua_mcp_skill import get_skill_content, scan_skills, sync_skills_to_chroma

    sys.stderr.write("Starting Telua MCP Multi-Skill Server (telua_skill & claude-code-java)...\n")
    sys.stderr.flush()

    while True:
        try:
            line = sys.stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue

            request = json.loads(line)
            req_id = request.get("id")
            method = request.get("method")
            params = request.get("params") or {}

            response = {"jsonrpc": "2.0", "id": req_id}

            if method == "initialize":
                response["result"] = {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {
                        "name": "telua-multi-skill-mcp",
                        "version": "1.1.0",
                        "description": "Model Context Protocol server for Telua Android Automotive & Claude Code Java Agent skills",
                    },
                    "capabilities": {"tools": {}},
                }
            elif method == "tools/list":
                response["result"] = {
                    "tools": [
                        {
                            "name": "list_skills",
                            "description": "List all Android Automotive, Java, AAOS VHAL, and Claude Code Java Agent skills across telua_skill and claude-code-java.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "source": {"type": "string", "description": "Filter by source: 'telua_skill' or 'claude_code_java'"},
                                    "category": {"type": "string", "description": "Filter by category: rules, examples, design, concurrency-review, spring-boot-patterns, security-audit, etc."},
                                },
                            },
                        },
                        {
                            "name": "get_skill",
                            "description": "Retrieve full source code or rule guide for a specific skill (e.g. 'concurrency-review', 'spring-boot-patterns', 'BinderServiceTemplate.java', 'thread_safety_concurrency_rule.md').",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "rel_path": {"type": "string", "description": "Relative path, skill name, or scoped path"},
                                },
                                "required": ["rel_path"],
                            },
                        },
                        {
                            "name": "sync_to_chroma",
                            "description": "Sync and index all skills from all configured sources into the local ChromaDB vector database (ai_agent/data).",
                            "inputSchema": {"type": "object", "properties": {}},
                        },
                    ]
                }
            elif method == "tools/call":
                tool_name = params.get("name")
                args = params.get("arguments") or {}

                if tool_name == "list_skills":
                    src = args.get("source")
                    cat = args.get("category")
                    all_s = scan_skills(source_id=src)
                    if cat:
                        all_s = [s for s in all_s if s["category"].lower() == cat.lower()]
                    response["result"] = {"content": [{"type": "text", "text": json.dumps(all_s, indent=2)}]}
                elif tool_name == "get_skill":
                    rel = args.get("rel_path") or ""
                    res = get_skill_content(rel)
                    if res:
                        response["result"] = {"content": [{"type": "text", "text": res["content"]}]}
                    else:
                        response["error"] = {"code": -32602, "message": f"Skill not found: {rel}"}
                elif tool_name == "sync_to_chroma":
                    res = sync_skills_to_chroma()
                    response["result"] = {"content": [{"type": "text", "text": json.dumps(res, indent=2)}]}
                else:
                    response["error"] = {"code": -32601, "message": f"Tool not found: {tool_name}"}
            else:
                response["error"] = {"code": -32601, "message": f"Method not supported: {method}"}

            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
        except Exception as exc:
            err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": str(exc)}}
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
