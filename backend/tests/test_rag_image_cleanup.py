import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import rag_image_cleanup as cleanup


class ImageCleanupTests(unittest.TestCase):
    def test_pdf_is_never_classified_as_deletable_image(self):
        self.assertFalse(cleanup.is_image({"name": "documents/book.pdf", "mime": "image/png"}))
        self.assertFalse(cleanup.is_image({"name": "materials/not-really.png", "mime": "application/pdf"}))
        self.assertTrue(cleanup.is_image({"name": "materials/crop.png", "mime": "image/png"}))

    def test_invalid_manifest_fails_before_any_delete(self):
        for name in ("documents/book.pdf", "../escape.png", "/outside.png"):
            with tempfile.TemporaryDirectory() as folder, patch.object(cleanup, "get_settings", return_value=SimpleNamespace(supabase_storage_bucket="bucket")), \
                 patch.object(cleanup.storage_service, "delete_objects") as delete:
                path = Path(folder) / "manifest.json"
                path.write_text(json.dumps({"bucket": "bucket", "images": [{"name": name, "mime": "image/png"}]}))
                with self.assertRaises(ValueError): cleanup.cleanup(path)
            delete.assert_not_called()

    def test_cleanup_deletes_exact_images_and_verifies_original_pdfs_retained(self):
        image = {"id": "img-id", "name": "materials/doc/regions/crop.png", "mime": "image/png"}
        pdf = {"id": "pdf-id", "name": "documents/book.pdf", "mime": "application/pdf"}
        manifest = {"bucket": "bucket", "images": [image], "retained": [pdf], "collections": []}
        after = {**manifest, "images": []}
        with tempfile.TemporaryDirectory() as folder, patch.object(cleanup, "get_settings", return_value=SimpleNamespace(supabase_storage_bucket="bucket")), \
             patch.object(cleanup, "inventory", side_effect=[manifest, after]), \
             patch.object(cleanup, "qdrant_request", return_value={"result": {"collections": []}}), \
             patch.object(cleanup.storage_service, "delete_objects") as delete:
            path = Path(folder) / "manifest.json"
            path.write_text(json.dumps(manifest))
            result = cleanup.cleanup(path)
        delete.assert_called_once_with([image["name"]])
        self.assertEqual(result["remaining_images"], 0)
        self.assertEqual(result["retained_objects"], 1)
