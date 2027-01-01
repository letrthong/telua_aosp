#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
# ==============================================================================
# web/ai/db/weaviate/store.py — Full Weaviate VectorDB implementation via native
# Weaviate v1 HTTP REST & GraphQL API (Multi-Tenancy + Hybrid/BM25/Vector Search).
#
# Zero external dependencies (pure Python stdlib: urllib.request, uuid, json).
# Mapping:
#   - collection_name                  --> Weaviate Class (PascalCase, e.g. TeluaAospKnowledge)
#   - shard_key(project, aosp_version) --> Weaviate Tenant (e.g. 'aosp_aaos__a16')
#   - doc_id                           --> deterministic uuid5(NAMESPACE_URL, f"{tenant}:{doc_id}")
# ==============================================================================

import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from ..base import (
    DEFAULT_COLLECTION_NAME,
    VectorDB,
    clean_tag,
    parse_shard_key,
    shard_key,
)

import logging
_log = logging.getLogger("telua.ai.weaviate_store")


def _to_weaviate_class(collection_name: str) -> str:
    """Convert snake_case collection name (e.g. 'telua_aosp_knowledge') to valid Weaviate PascalCase class."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", str(collection_name or DEFAULT_COLLECTION_NAME)) if p]
    if not parts:
        return "TeluaAospKnowledge"
    cls = "".join(p[:1].upper() + p[1:] for p in parts)
    if not cls[0].isalpha():
        cls = "Telua" + cls
    return cls


def _deterministic_uuid(tenant: str, doc_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"telua:{tenant}:{doc_id}"))


def _gql_escape(s: str) -> str:
    return str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "")


class WeaviateVectorDB(VectorDB):
    """Full Weaviate VectorDB backend using Weaviate v1 REST + GraphQL API.

    Supports:
      - Multi-Tenancy: each (project, aosp_version) shard maps 1-to-1 to a Weaviate Tenant.
      - Idempotent batch upsert with deterministic UUIDv5.
      - Hybrid / BM25 / nearVector GraphQL search with optional `source_id` filter.
      - Tenant listing, shard stats, source deletion, and shard drop.
    """

    backend_name = "weaviate"

    def __init__(self, base_dir: Optional[Path] = None, config: Optional[Dict[str, Any]] = None):
        super().__init__(base_dir=base_dir, config=config)
        self.url = (
            str(self.config.get("url") or "").strip().rstrip("/")
            or str(os.environ.get("WEAVIATE_URL") or "http://localhost:8080").strip().rstrip("/")
        )
        self.api_key = (
            str(self.config.get("api_key") or "").strip()
            or str(os.environ.get("WEAVIATE_API_KEY") or "").strip()
        )
        self._lock = threading.Lock()
        self._ensured_classes: Set[str] = set()
        self._ensured_tenants: Set[Tuple[str, str]] = set()
        self._thread_local = threading.local()

    def _set_last_query_warnings(self, warnings: List[str]) -> None:
        self._thread_local.last_query_warnings = list(warnings or [])

    def get_last_query_warnings(self) -> List[str]:
        return list(getattr(self._thread_local, "last_query_warnings", []) or [])

    # ------------------------------------------------------------------
    # Low-level HTTP helpers
    # ------------------------------------------------------------------
    def _headers(self, has_body: bool = False) -> Dict[str, str]:
        h = {"Accept": "application/json", "User-Agent": "Telua-AI-Agent"}
        if has_body:
            h["Content-Type"] = "application/json"
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Any] = None,
        timeout: int = 15,
    ) -> Tuple[int, Any]:
        url = f"{self.url}{path if path.startswith('/') else '/' + path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(payload is not None), method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = getattr(resp, "status", 200)
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return code, {}
                try:
                    return code, json.loads(raw)
                except ValueError:
                    return code, raw
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", errors="replace").strip()
            except Exception as _exc:
                _log.debug("_request ignored error: %s", _exc, exc_info=True)
            try:
                parsed = json.loads(raw) if raw else {"error": exc.reason}
            except ValueError:
                parsed = {"error": raw or exc.reason}
            return exc.code, parsed

    def _ensure_class(self, cls_name: str) -> None:
        with self._lock:
            if cls_name in self._ensured_classes:
                return
        code, _ = self._request("GET", f"/v1/schema/{cls_name}", timeout=10)
        if code == 200:
            with self._lock:
                self._ensured_classes.add(cls_name)
            return

        schema = {
            "class": cls_name,
            "description": "Telua AOSP AI Agent sharded knowledge store",
            "multiTenancyConfig": {"enabled": True, "autoTenantCreation": True},
            "properties": [
                {"name": "doc_id", "dataType": ["text"]},
                {"name": "text", "dataType": ["text"]},
                {"name": "source_id", "dataType": ["text"]},
                {"name": "source_name", "dataType": ["text"]},
                {"name": "source", "dataType": ["text"]},
                {"name": "project", "dataType": ["text"]},
                {"name": "aosp_version", "dataType": ["text"]},
                {"name": "api_level", "dataType": ["int"]},
                {"name": "topic", "dataType": ["text"]},
                {"name": "category", "dataType": ["text"]},
                {"name": "visibility", "dataType": ["text"]},
                {"name": "is_private", "dataType": ["boolean"]},
                {"name": "meta_json", "dataType": ["text"]},
            ],
        }
        c_code, body = self._request("POST", "/v1/schema", payload=schema, timeout=15)
        if c_code not in (200, 201, 422):
            raise RuntimeError(f"Failed to create Weaviate class '{cls_name}' (HTTP {c_code}): {body}")
        with self._lock:
            self._ensured_classes.add(cls_name)

    def _ensure_tenant(self, cls_name: str, tenant: str) -> None:
        self._ensure_class(cls_name)
        key = (cls_name, tenant)
        with self._lock:
            if key in self._ensured_tenants:
                return
        code, body = self._request(
            "POST",
            f"/v1/schema/{cls_name}/tenants",
            payload=[{"name": tenant}],
            timeout=10,
        )
        # 200 = created; 422 = tenant already exists
        if code not in (200, 201, 422):
            raise RuntimeError(f"Failed to create Weaviate tenant '{tenant}' (HTTP {code}): {body}")
        with self._lock:
            self._ensured_tenants.add(key)

    def _list_tenants(self, cls_name: str) -> List[str]:
        code, body = self._request("GET", f"/v1/schema/{cls_name}/tenants", timeout=10)
        if code != 200 or not isinstance(body, list):
            return []
        return [str(t.get("name") or "") for t in body if isinstance(t, dict) and t.get("name")]

    def _matching_tenants(self, cls_name: str, project: str = "", aosp_version: str = "") -> List[str]:
        p = clean_tag(project, "")
        v = clean_tag(aosp_version, "")
        if p and v:
            return [shard_key(p, v)]
        all_t = self._list_tenants(cls_name)
        if not p and not v:
            return all_t
        matched = []
        for t in all_t:
            tp, tv = parse_shard_key(t)
            if p and tp != p:
                continue
            if v and tv != v:
                continue
            matched.append(t)
        return matched

    # ------------------------------------------------------------------
    # VectorDB interface implementation
    # ------------------------------------------------------------------
    def is_available(self) -> Tuple[bool, str]:
        try:
            code, body = self._request("GET", "/v1/.well-known/ready", timeout=6)
            if 200 <= code < 300:
                return True, ""
            return False, f"Weaviate not ready (HTTP {code}): {body}"
        except Exception as exc:
            return False, f"Cannot connect to Weaviate at {self.url}: {exc}"

    def upsert(
        self,
        ids: List[str],
        documents: List[str],
        metadatas: List[Dict],
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        embeddings: Optional[List[List[float]]] = None,
    ) -> None:
        if not ids:
            return
        cls_name = _to_weaviate_class(collection_name)
        sk = shard_key(project, aosp_version)
        self._ensure_tenant(cls_name, sk)

        objects = []
        for idx, doc_id in enumerate(ids):
            text = str(documents[idx] if idx < len(documents) else "")
            meta = dict(metadatas[idx] if idx < len(metadatas) and isinstance(metadatas[idx], dict) else {})
            is_priv = bool(meta.get("is_private") or str(meta.get("visibility") or "").lower() == "private")
            props = {
                "doc_id": str(doc_id),
                "text": text,
                "source_id": str(meta.get("source_id") or ""),
                "source_name": str(meta.get("source_name") or ""),
                "source": str(meta.get("source") or ""),
                "project": str(meta.get("project") or clean_tag(project, "global")),
                "aosp_version": str(meta.get("aosp_version") or clean_tag(aosp_version, "shared")),
                "api_level": int(meta["api_level"]) if str(meta.get("api_level") or "").isdigit() else 0,
                "topic": str(meta.get("topic") or ""),
                "category": str(meta.get("category") or ""),
                "visibility": "private" if is_priv else "public",
                "is_private": is_priv,
                "meta_json": json.dumps(meta, ensure_ascii=False),
            }
            obj = {
                "class": cls_name,
                "id": _deterministic_uuid(sk, str(doc_id)),
                "tenant": sk,
                "properties": props,
            }
            if embeddings and idx < len(embeddings) and embeddings[idx]:
                obj["vector"] = embeddings[idx]
            objects.append(obj)

        # Send in batches of 100
        for start in range(0, len(objects), 100):
            batch = objects[start : start + 100]
            code, body = self._request("POST", "/v1/batch/objects", payload={"objects": batch}, timeout=30)
            if code not in (200, 201):
                raise RuntimeError(f"Weaviate batch upsert failed (HTTP {code}): {body}")
            # Weaviate can return HTTP 200 with per-object errors inside the response list
            obj_errors: List[str] = []
            if isinstance(body, list):
                for item in body:
                    if not isinstance(item, dict):
                        continue
                    res = item.get("result") or {}
                    errs = res.get("errors")
                    status = str(res.get("status") or "").upper()
                    if errs or status == "FAILED":
                        if isinstance(errs, dict) and isinstance(errs.get("error"), list):
                            msgs = [str(e.get("message") or e) for e in errs["error"] if isinstance(e, dict)]
                            obj_errors.append("; ".join(msgs) or str(errs))
                        else:
                            obj_errors.append(str(errs or f"status={status}"))
            elif isinstance(body, dict) and body.get("error"):
                obj_errors.append(str(body.get("error")))
            if obj_errors:
                sample = "; ".join(obj_errors[:3])
                raise RuntimeError(
                    f"Weaviate batch upsert reported {len(obj_errors)} object error(s): {sample}"
                )

    def add(
        self,
        doc_id: str,
        document: str,
        metadata: Dict,
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        embedding: Optional[List[float]] = None,
    ) -> str:
        sk = shard_key(project, aosp_version)
        self.upsert(
            ids=[doc_id],
            documents=[document],
            metadatas=[metadata or {}],
            project=project,
            aosp_version=aosp_version,
            collection_name=collection_name,
            embeddings=[embedding] if embedding is not None else None,
        )
        return sk

    def query(
        self,
        query_text: str,
        n_results: int = 4,
        project: str = "",
        aosp_version: str = "",
        source_id: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
        search_mode: str = "hybrid",
        alpha: float = 0.5,
        query_embedding: Optional[List[float]] = None,
    ) -> Tuple[List[dict], List[str]]:
        cls_name = _to_weaviate_class(collection_name)
        tenants = self._matching_tenants(cls_name, project=project, aosp_version=aosp_version)
        if not tenants:
            return [], []

        limit = max(1, min(int(n_results or 4), 50))
        q_esc = _gql_escape(query_text)
        src_clean = clean_tag(source_id, "")
        where_clause = ""
        if src_clean:
            where_clause = f', where: {{path: ["source_id"], operator: Equal, valueText: "{_gql_escape(src_clean)}"}}'

        mode = (search_mode or "hybrid").strip().lower()
        if mode == "vector" and query_embedding:
            vec_str = json.dumps(query_embedding)
            search_clause = f"nearVector: {{vector: {vec_str}}}"
        elif mode == "keyword":
            search_clause = f'bm25: {{query: "{q_esc}"}}'
        else:
            vec_part = f", vector: {json.dumps(query_embedding)}" if query_embedding else ""
            search_clause = f'hybrid: {{query: "{q_esc}", alpha: {float(alpha)}{vec_part}}}'

        records = []
        queried = []
        warnings: List[str] = []
        for t in tenants:
            gql = (
                f'{{ Get {{ {cls_name}(tenant: "{_gql_escape(t)}", {search_clause}, limit: {limit}{where_clause}) {{ '
                f"doc_id text source_id source_name source project aosp_version api_level topic category visibility is_private meta_json "
                f"_additional {{ id score distance }} "
                f"}} }} }}"
            )
            code, body = self._request("POST", "/v1/graphql", payload={"query": gql}, timeout=15)
            if code != 200 or not isinstance(body, dict):
                warnings.append(f"weaviate query failed on tenant '{t}': HTTP {code}")
                continue
            gql_errors = body.get("errors")
            if gql_errors:
                err_msgs = [
                    str(e.get("message") or e) if isinstance(e, dict) else str(e)
                    for e in (gql_errors if isinstance(gql_errors, list) else [gql_errors])
                ]
                warnings.append(f"weaviate GraphQL error on tenant '{t}': {'; '.join(err_msgs[:2])}")
                if not ((body.get("data") or {}).get("Get") or {}).get(cls_name):
                    continue
            queried.append(t)
            items = (((body.get("data") or {}).get("Get") or {}).get(cls_name) or [])
            for it in items:
                if not isinstance(it, dict):
                    continue
                addl = it.get("_additional") or {}
                # Convert Weaviate score (higher=better) to distance (lower=better) for ChromaDB parity
                if addl.get("distance") is not None:
                    dist = float(addl["distance"])
                elif addl.get("score") is not None:
                    dist = max(0.0, 1.0 - float(addl["score"]))
                else:
                    dist = 0.5
                meta = {}
                if it.get("meta_json"):
                    try:
                        meta = json.loads(it["meta_json"])
                    except ValueError:
                        meta = {}
                meta.setdefault("source_id", it.get("source_id") or "")
                meta.setdefault("source_name", it.get("source_name") or "")
                meta.setdefault("source", it.get("source") or "")
                meta.setdefault("project", it.get("project") or "")
                meta.setdefault("aosp_version", it.get("aosp_version") or "")
                meta.setdefault("topic", it.get("topic") or "")
                meta.setdefault("category", it.get("category") or "")
                meta["visibility"] = it.get("visibility") or ("private" if it.get("is_private") else "public")
                meta["is_private"] = bool(it.get("is_private"))
                records.append({
                    "id": str(it.get("doc_id") or addl.get("id") or ""),
                    "text": str(it.get("text") or ""),
                    "meta": meta,
                    "distance": round(dist, 4),
                    "shard": t,
                })

        self._set_last_query_warnings(warnings)
        records.sort(key=lambda r: r.get("distance", 1.0))
        return records[:limit], queried

    def delete_ids(
        self,
        ids: List[str],
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> int:
        if not ids:
            return 0
        cls_name = _to_weaviate_class(collection_name)
        sk = shard_key(project, aosp_version)
        deleted = 0
        for doc_id in ids:
            uid = _deterministic_uuid(sk, str(doc_id))
            qs = urllib.parse.urlencode({"tenant": sk})
            code, _ = self._request("DELETE", f"/v1/objects/{cls_name}/{uid}?{qs}", timeout=10)
            if code in (200, 204):
                deleted += 1
        return deleted

    def delete_by_source(
        self,
        source_id: str,
        project: str = "",
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> int:
        src = clean_tag(source_id, "")
        if not src:
            return 0
        cls_name = _to_weaviate_class(collection_name)
        tenants = self._matching_tenants(cls_name, project=project, aosp_version=aosp_version)
        total = 0
        errors: List[str] = []
        for t in tenants:
            payload = {
                "match": {
                    "class": cls_name,
                    "where": {
                        "path": ["source_id"],
                        "operator": "Equal",
                        "valueText": src,
                    },
                },
                "output": "minimal",
            }
            qs = urllib.parse.urlencode({"tenant": t})
            code, body = self._request("DELETE", f"/v1/batch/objects?{qs}", payload=payload, timeout=20)
            if code not in (200, 204):
                errors.append(f"{t}: HTTP {code} ({body})")
                continue
            if isinstance(body, dict):
                results = body.get("results") or {}
                total += int(results.get("successful") or 0)
                failed = int(results.get("failed") or 0)
                if failed > 0:
                    errors.append(f"{t}: {failed} object(s) failed to delete")
        if errors:
            raise RuntimeError(
                f"Weaviate delete_by_source('{src}') failed on {len(errors)} tenant(s): {'; '.join(errors)}"
            )
        return total

    def drop_shard(
        self,
        project: str,
        aosp_version: str = "",
        collection_name: str = DEFAULT_COLLECTION_NAME,
    ) -> bool:
        cls_name = _to_weaviate_class(collection_name)
        sk = shard_key(project, aosp_version)
        code, _ = self._request("DELETE", f"/v1/schema/{cls_name}/tenants", payload=[sk], timeout=10)
        with self._lock:
            self._ensured_tenants.discard((cls_name, sk))
        return code in (200, 204)

    def _count_tenant(self, cls_name: str, tenant: str) -> int:
        gql = f'{{ Aggregate {{ {cls_name}(tenant: "{_gql_escape(tenant)}") {{ meta {{ count }} }} }} }}'
        code, body = self._request("POST", "/v1/graphql", payload={"query": gql}, timeout=10)
        if code != 200 or not isinstance(body, dict):
            return 0
        agg = (((body.get("data") or {}).get("Aggregate") or {}).get(cls_name) or [])
        if agg and isinstance(agg[0], dict):
            return int(((agg[0].get("meta") or {}).get("count") or 0))
        return 0

    def status(self, collection_name: str = DEFAULT_COLLECTION_NAME) -> dict:
        ok, err = self.is_available()
        cls_name = _to_weaviate_class(collection_name)
        shards = []
        total_docs = 0
        if ok:
            for t in self._list_tenants(cls_name):
                cnt = self._count_tenant(cls_name, t)
                proj, ver = parse_shard_key(t)
                shards.append({
                    "key": t,
                    "shard": t,
                    "project": proj,
                    "aosp_version": ver,
                    "doc_count": cnt,
                    "size_bytes": 0,
                })
                total_docs += cnt
        return {
            "ok": True,
            "backend": self.backend_name,
            "installed": ok,
            "error": err,
            "collection": collection_name,
            "collections": [cls_name] if ok else [],
            "doc_count": total_docs,
            "shards": shards,
            "shard_count": len(shards),
            "path": self.url,
        }

    def close(self) -> None:
        with self._lock:
            self._ensured_classes.clear()
            self._ensured_tenants.clear()
