"""Re-embed stored Qdrant text into new collections, then publish atomically.

Run from the repository root with PYTHONPATH=backend:
  python -m app.reembed --stage --manifest output/assessment/reembedding/gemini.json
  python -m app.reembed --publish output/assessment/reembedding/gemini.json

Staging leaves PostgreSQL, source vectors, PDFs and cropped images intact.
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from psycopg.types.json import Jsonb

from app.config import get_settings
from app.db import close_pool, get_conn
from app.observability import configure_logging, event, log_step
from app.routers.vectors import (
    TEXT_MODALITIES, _build_node_points, _embed_passages, _embedding_batches,
    delete_document_points, document_collection, ensure_materials_collection, qdrant_request,
)


def migration_plan(settings):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("""SELECT i.document_id, i.collection_name, i.embedding_model, i.chunk_count, i.updated_at,
                              COALESCE(d.metadata->>'library', 'materials') AS library
                       FROM public.document_indexes i JOIN public.documents d ON d.id=i.document_id
                       WHERE i.status='ready' ORDER BY i.document_id""")
        documents = cur.fetchall()
    plan = []
    for doc in documents:
        target = document_collection(settings, doc["library"])
        if doc["embedding_model"] == settings.embedding_model and doc["collection_name"] == target:
            continue
        if target == doc["collection_name"]:
            raise ValueError("Migration cần collection mới; không ghi đè collection nguồn")
        plan.append({"document_id": str(doc["document_id"]), "source_collection": doc["collection_name"],
                     "source_model": doc["embedding_model"], "source_updated_at": doc["updated_at"].isoformat(),
                     "source_count": doc["chunk_count"], "target_collection": target})
    return {"model": settings.embedding_model, "revision": settings.embedding_revision,
            "dimensions": settings.embedding_dimensions, "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "planned", "documents": plan}


def _document_filter(document_id):
    return {"must": [{"key": "document_id", "match": {"value": document_id}}]}


def _scroll_document(collection, document_id):
    points, offset = [], None
    while True:
        body = {"filter": _document_filter(document_id), "limit": 256, "with_payload": True, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        data = qdrant_request("POST", f"/collections/{collection}/points/scroll", json=body)["result"]
        points.extend(data["points"])
        offset = data.get("next_page_offset")
        if offset is None:
            return points


def _verify_staged(doc):
    body = {"filter": _document_filter(doc["document_id"]), "exact": True}
    total = qdrant_request("POST", f"/collections/{doc['target_collection']}/points/count", json=body)["result"]["count"]
    if total != doc["target_count"]:
        raise ValueError(f"Số node staging không khớp tài liệu {doc['document_id']}")
    body["filter"]["must"].append({"key": "has_embedding", "match": {"value": True}})
    embedded = qdrant_request("POST", f"/collections/{doc['target_collection']}/points/count", json=body)["result"]["count"]
    if embedded != doc["embedded_count"]:
        raise ValueError(f"Số vector staging không khớp tài liệu {doc['document_id']}")


def _save(manifest, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def stage(settings, manifest_path):
    manifest = migration_plan(settings)
    if Path(manifest_path).exists():
        previous = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        fields = ("document_id", "source_collection", "source_model", "source_updated_at", "source_count", "target_collection")
        if previous.get("status") in ("planned", "staged") and all(previous.get(key) == manifest[key] for key in ("model", "revision", "dimensions")):
            old_docs = previous["documents"]
            if [[doc[key] for key in fields] for doc in old_docs] == [[doc[key] for key in fields] for doc in manifest["documents"]]:
                manifest = previous
    _save(manifest, manifest_path)
    for target in sorted({doc["target_collection"] for doc in manifest["documents"]}):
        ensure_materials_collection(target)
    for doc in manifest["documents"]:
        if doc.get("staged"):
            _verify_staged(doc)
            event("reembedding.document.resumed", document_id=doc["document_id"])
            continue
        with log_step("reembedding.document", document_id=doc["document_id"], source=doc["source_collection"], target=doc["target_collection"]):
            source = _scroll_document(doc["source_collection"], doc["document_id"])
            if len(source) != doc["source_count"]:
                raise ValueError(f"Nguồn thiếu/thừa node cho tài liệu {doc['document_id']}; chưa đổi chỉ mục")
            nodes = [{"node_id": str(point["id"]), **{key: value for key, value in point["payload"].items()
                      if key not in ("embedding_model", "embedding_revision", "has_embedding", "image_path", "nearby_node_ids", "paired_node_id")}}
                     for point in source if point["payload"].get("modality") in TEXT_MODALITIES and point["payload"].get("text", "").strip()]
            if not nodes:
                raise ValueError("Tài liệu không có text đã parse để chuyển chỉ mục")
            vector_cache = Path(manifest_path).with_name(f"{Path(manifest_path).stem}.{doc['document_id']}.vectors.json")
            vectors_by_id = json.loads(vector_cache.read_text(encoding="utf-8")) if vector_cache.exists() else {}
            remaining = [node for node in nodes if node["node_id"] not in vectors_by_id]
            for _, _, _, batch in _embedding_batches(remaining):
                vectors = _embed_passages([node["text"] for node in batch])
                vectors_by_id.update((node["node_id"], vector) for node, vector in zip(batch, vectors, strict=True))
                _save(vectors_by_id, vector_cache)
            base = {"document_id": doc["document_id"], "embedding_model": settings.embedding_model,
                    "embedding_revision": settings.embedding_revision}
            points = _build_node_points(nodes, base, vectors_by_id)
            delete_document_points(doc["target_collection"], doc["document_id"])
            for offset in range(0, len(points), 64):
                qdrant_request("PUT", f"/collections/{doc['target_collection']}/points?wait=true", json={"points": points[offset:offset + 64]})
            doc["embedded_count"] = len(vectors_by_id)
            doc["target_count"] = len(points)
            _verify_staged(doc)
            doc["staged"] = True
            _save(manifest, manifest_path)
            event("reembedding.document.staged", document_id=doc["document_id"], nodes=len(points), text_vectors=len(vectors_by_id))
    manifest["status"] = "staged"
    _save(manifest, manifest_path)
    return manifest


def publish(settings, manifest_path):
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if manifest["status"] != "staged" or (manifest["model"], manifest["revision"], manifest["dimensions"]) != (
            settings.embedding_model, settings.embedding_revision, settings.embedding_dimensions):
        raise ValueError("Manifest chưa staging xong hoặc khác cấu hình embedding")
    for doc in manifest["documents"]:
        if not doc.get("staged"):
            raise ValueError("Còn tài liệu chưa staging")
        _verify_staged(doc)
    ids = [doc["document_id"] for doc in manifest["documents"]]
    if ids:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("""SELECT i.document_id, i.collection_name, i.embedding_model, i.updated_at, i.status, d.metadata
                           FROM public.document_indexes i JOIN public.documents d ON d.id=i.document_id
                           WHERE i.document_id = ANY(%s::uuid[]) FOR UPDATE OF i,d""", (ids,))
            current = {str(row["document_id"]): row for row in cur.fetchall()}
            for doc in manifest["documents"]:
                row = current.get(doc["document_id"])
                if row is None or row["status"] != "ready" or (row["collection_name"], row["embedding_model"], row["updated_at"].isoformat()) != (
                        doc["source_collection"], doc["source_model"], doc["source_updated_at"]):
                    raise ValueError("Tài liệu đã thay đổi trong lúc staging; không publish bất kỳ tài liệu nào")
            for doc in manifest["documents"]:
                cur.execute("""UPDATE public.document_indexes SET collection_name=%s, embedding_model=%s,
                               chunk_count=%s, updated_at=now() WHERE document_id=%s""",
                            (doc["target_collection"], settings.embedding_model, doc["target_count"], doc["document_id"]))
                metadata = current[doc["document_id"]]["metadata"] or {}
                archives = list(dict.fromkeys([*metadata.get("previous_vector_collections", []), doc["source_collection"]]))
                # Deleting a document later also removes its archived vectors.
                cur.execute("UPDATE public.documents SET metadata=COALESCE(metadata, '{}'::jsonb) || %s WHERE id=%s",
                            (Jsonb({"previous_vector_collections": archives}), doc["document_id"]))
            conn.commit()
    manifest.update(status="published", published_at=datetime.now(timezone.utc).isoformat())
    _save(manifest, manifest_path)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", action="store_true")
    parser.add_argument("--manifest", default="output/assessment/reembedding/gemini.json")
    parser.add_argument("--publish")
    args = parser.parse_args()
    configure_logging()
    settings = get_settings()
    try:
        if args.publish:
            result = publish(settings, args.publish)
        elif args.stage:
            result = stage(settings, args.manifest)
        else:
            result = migration_plan(settings)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        close_pool()


if __name__ == "__main__":
    main()
