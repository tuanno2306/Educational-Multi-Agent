"""Inventory and remove legacy RAG images, preserving original PDFs and text.

python -m app.rag_image_cleanup --manifest output/assessment/parser-migration/image-cleanup.json
python -m app.rag_image_cleanup --apply output/assessment/parser-migration/image-cleanup.json
"""

import argparse
import json
from pathlib import Path, PurePosixPath

from app.config import get_settings
from app.db import close_pool, get_conn
from app.observability import configure_logging, event
from app.routers.vectors import TEXT_MODALITIES, qdrant_request
from app.storage import storage_service


IMAGE_MODALITIES = ["image", "table_image", "formula_image", "page_image"]
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".svg", ".avif", ".heic"}


def is_image(item):
    name = item["name"]
    if PurePosixPath(name).suffix.lower() == ".pdf":
        return False
    mime = (item.get("mime") or "").lower().split(";", 1)[0]
    return mime.startswith("image/") if mime else PurePosixPath(name).suffix.lower() in IMAGE_SUFFIXES


def inventory():
    settings = get_settings()
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id::text AS id,name,metadata->>'mimetype' AS mime FROM storage.objects WHERE bucket_id=%s ORDER BY name",
                    (settings.supabase_storage_bucket,))
        objects = cur.fetchall()
        cur.execute("SELECT i.collection_name,d.metadata FROM public.documents d JOIN public.document_indexes i ON i.document_id=d.id")
        collections = set()
        for row in cur.fetchall():
            collections.add(row["collection_name"])
            collections.update((row["metadata"] or {}).get("previous_vector_collections", []))
    return {"bucket": settings.supabase_storage_bucket, "images": [item for item in objects if is_image(item)],
            "retained": [item for item in objects if not is_image(item)], "collections": sorted(name for name in collections if name)}


def _validate_image(item):
    path = PurePosixPath(item["name"])
    if not is_image(item) or path.is_absolute() or ".." in path.parts:
        raise ValueError("Danh sách xóa chứa đường dẫn không phải ảnh hoặc không hợp lệ")


def cleanup(manifest_path):
    path = Path(manifest_path)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["bucket"] != get_settings().supabase_storage_bucket:
        raise ValueError("Bucket trong manifest khác cấu hình hiện tại")
    for item in manifest["images"]:
        _validate_image(item)
    current = inventory()
    by_name = {item["name"]: item for item in current["images"]}
    keys = []
    for item in manifest["images"]:
        now = by_name.get(item["name"])
        if now is not None:
            if now["id"] != item["id"]:
                raise ValueError("Ảnh đã bị thay thế sau lúc kiểm kê; cần kiểm kê lại trước khi xóa")
            keys.append(item["name"])
    names = {row["name"] for row in qdrant_request("GET", "/collections")["result"]["collections"]}
    removed_points = {}
    image_filter = {"must": [{"key": "modality", "match": {"any": IMAGE_MODALITIES}}]}
    for collection in sorted(set(manifest["collections"]) | set(current["collections"])):
        if collection not in names:
            continue
        count = qdrant_request("POST", f"/collections/{collection}/points/count", json={"filter": image_filter, "exact": True})["result"]["count"]
        if count:
            qdrant_request("POST", f"/collections/{collection}/points/delete?wait=true", json={"filter": image_filter})
        qdrant_request("POST", f"/collections/{collection}/points/payload/delete?wait=true", json={
            "keys": ["image_path", "nearby_node_ids", "paired_node_id"],
            "filter": {"must": [{"key": "modality", "match": {"any": list(TEXT_MODALITIES)}}]},
        })
        remaining = qdrant_request("POST", f"/collections/{collection}/points/count", json={"filter": image_filter, "exact": True})["result"]["count"]
        if remaining:
            raise ValueError("Qdrant còn node ảnh; chưa xóa ảnh trên Storage")
        removed_points[collection] = count
    # The Storage API receives only exact image keys from the reviewed inventory.
    # SQL is used to verify metadata; object deletion always uses Storage API.
    storage_service.delete_objects(keys)
    after = inventory()
    if after["images"]:
        raise ValueError("Storage còn ảnh hoặc có ảnh mới được tạo; cần kiểm kê lại")
    retained = {(item["name"], item["id"]) for item in after["retained"]}
    if not all((item["name"], item["id"]) in retained for item in manifest["retained"]):
        raise ValueError("Có tệp không phải ảnh đã thay đổi trong lúc dọn dữ liệu")
    result = {"status": "completed", "bucket": manifest["bucket"], "requested_images": len(manifest["images"]),
              "deleted_now": len(keys), "remaining_images": 0, "retained_objects": len(after["retained"]),
              "qdrant_image_points_removed": removed_points}
    path.with_suffix(".result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    event("rag.images.cleaned", **result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="output/assessment/parser-migration/image-cleanup.json")
    parser.add_argument("--apply")
    args = parser.parse_args()
    configure_logging()
    try:
        if args.apply:
            result = cleanup(args.apply)
        else:
            result = inventory()
            path = Path(args.manifest)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            result = {"bucket": result["bucket"], "images": len(result["images"]), "retained": len(result["retained"]), "collections": result["collections"]}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        close_pool()


if __name__ == "__main__":
    main()
