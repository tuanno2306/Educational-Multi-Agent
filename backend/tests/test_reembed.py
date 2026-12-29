import copy
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app import reembed
from app.auth import User
from app.routers.vectors import _build_node_points
from app.routers import materials


def manifest():
    return {"status": "planned", "model": "gemini-embedding-2", "revision": "revision", "dimensions": 1024,
            "documents": [{"document_id": "doc1", "source_collection": "old", "target_collection": "new",
                "source_count": 2, "source_model": "legacy", "source_updated_at": "2026-01-01T00:00:00+00:00"}]}


class ReembeddingTests(unittest.TestCase):
    def settings(self):
        return SimpleNamespace(embedding_model="gemini-embedding-2", embedding_revision="revision", embedding_dimensions=1024)

    def test_staging_preserves_text_and_drops_images_without_changing_database(self):
        original = [{"id": "text-id", "payload": {"document_id": "doc1", "modality": "text", "text": "Cộng số thập phân",
                        "embedding_model": "legacy", "nearby_node_ids": ["image-id"]}},
                    {"id": "image-id", "payload": {"document_id": "doc1", "modality": "image", "image_path": "materials/doc1/crop.png",
                        "embedding_model": "legacy", "nearby_node_ids": ["text-id"]}}]
        writes = []
        def qdrant(method, path, json):
            if path.endswith("/points/count"):
                return {"result": {"count": 1}}
            writes.extend(copy.deepcopy(json["points"]))
            return {"result": {}}
        with tempfile.TemporaryDirectory() as folder, patch.object(reembed, "migration_plan", return_value=manifest()), \
             patch.object(reembed, "ensure_materials_collection"), patch.object(reembed, "_scroll_document", return_value=original), \
             patch.object(reembed, "_embed_passages", return_value=[[.6, .8]]) as embed, \
             patch.object(reembed, "delete_document_points") as delete, patch.object(reembed, "qdrant_request", side_effect=qdrant), \
             patch.object(reembed, "get_conn") as database:
            result = reembed.stage(self.settings(), Path(folder) / "manifest.json")
        embed.assert_called_once_with(["Cộng số thập phân"])
        delete.assert_called_once_with("new", "doc1")
        database.assert_not_called()
        self.assertEqual(result["status"], "staged")
        self.assertEqual([p["id"] for p in writes], ["text-id"])
        self.assertEqual(writes[0]["payload"]["embedding_model"], "gemini-embedding-2")
        self.assertNotIn("nearby_node_ids", writes[0]["payload"])
        self.assertNotIn("image_path", writes[0]["payload"])
        self.assertEqual(result["documents"][0]["target_count"], 1)

    def test_failed_staging_never_publishes_database_or_deletes_source(self):
        source = [{"id": "t", "payload": {"document_id": "doc1", "modality": "text", "text": "Bài toán"}}]
        plan = manifest()
        plan["documents"][0]["source_count"] = 1
        with tempfile.TemporaryDirectory() as folder, patch.object(reembed, "migration_plan", return_value=plan), \
             patch.object(reembed, "ensure_materials_collection"), patch.object(reembed, "_scroll_document", return_value=source), \
             patch.object(reembed, "_embed_passages", side_effect=RuntimeError("test failure")), \
             patch.object(reembed, "delete_document_points") as delete, patch.object(reembed, "get_conn") as database:
            path = Path(folder) / "manifest.json"
            with self.assertRaises(RuntimeError):
                reembed.stage(self.settings(), path)
            self.assertEqual(json.loads(path.read_text())["status"], "planned")
        delete.assert_not_called()
        database.assert_not_called()

    def test_publish_refuses_documents_changed_since_staging_before_any_updates(self):
        plan = manifest()
        plan["status"] = "staged"
        plan["documents"][0].update(staged=True, embedded_count=1)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{"document_id": "doc1", "status": "ready", "collection_name": "old", "embedding_model": "legacy",
                                        "updated_at": datetime(2026, 2, 1, tzinfo=timezone.utc), "metadata": {}}]
        with tempfile.TemporaryDirectory() as folder, patch.object(reembed, "_verify_staged"), \
             patch.object(reembed, "get_conn") as database:
            database.return_value.__enter__.return_value = connection
            path = Path(folder) / "manifest.json"
            path.write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                reembed.publish(self.settings(), path)
        self.assertEqual(cursor.execute.call_count, 1)
        connection.commit.assert_not_called()

    def test_new_upload_discards_image_nodes_and_links(self):
        nodes = [{"node_id": "t", "modality": "text", "text": "Đổi đơn vị", "nearby_node_ids": ["i"]},
                 {"node_id": "i", "modality": "image", "image_bytes": b"crop", "nearby_node_ids": ["t"]}]
        points = _build_node_points(nodes, {"document_id": "doc", "embedding_model": "gemini-embedding-2"}, {"t": [1., 0.]})
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["id"], "t")
        self.assertNotIn("image_path", points[0]["payload"])
        self.assertNotIn("nearby_node_ids", points[0]["payload"])

    def test_document_delete_also_cleans_archived_vectors(self):
        doc_id = uuid4()
        admin = User(
            id=uuid4(),
            username="admin",
            full_name="Quản trị viên",
            role="admin",
            student_id=None,
            must_change_password=False,
        )
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [
            {"status": "ready", "collection_name": "new", "storage_path": "doc.pdf",
             "uploaded_by": None,
             "metadata": {"previous_vector_collections": ["old"]}},
            {"count": 0}, {"id": doc_id},
        ]
        with patch.object(materials, "get_conn") as database, \
             patch.object(materials, "get_settings", return_value=SimpleNamespace(qdrant_materials_collection="new")), \
             patch.object(materials, "qdrant_request", return_value={"result": {"collections": [{"name": "old"}, {"name": "new"}]}}), \
             patch.object(materials, "delete_document_points") as delete, \
             patch.object(materials.storage_service, "delete_material_objects") as storage:
            database.return_value.__enter__.return_value = connection
            self.assertTrue(materials.delete_document(doc_id, user=admin)["deleted"])
        self.assertEqual([call.args for call in delete.call_args_list], [("new", str(doc_id)), ("old", str(doc_id))])
        storage.assert_called_once_with(str(doc_id), "doc.pdf")
