import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app import storage
from app.config import ROOT_DIR, Settings
from app.storage import LocalStorageService, SupabaseStorageService, create_storage_service


class LocalStorageTests(unittest.TestCase):
    def test_upload_put_get_roundtrip_and_mime_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = LocalStorageService(tmp)

            uploaded = service.upload_bytes(b"%PDF-1.4 sample", "BaiTap.PDF", folder="documents")
            self.assertEqual(
                set(uploaded.keys()),
                {"bucket", "object_key", "content_type", "size", "url"},
            )
            self.assertTrue(uploaded["object_key"].startswith("documents/"))
            self.assertTrue(uploaded["object_key"].endswith(".pdf"))
            self.assertEqual(uploaded["content_type"], "application/pdf")
            self.assertEqual(uploaded["size"], len(b"%PDF-1.4 sample"))
            self.assertEqual(uploaded["url"], f"/api/files/{uploaded['object_key']}")

            data, mime = service.get_object_bytes(uploaded["object_key"])
            self.assertEqual(data, b"%PDF-1.4 sample")
            self.assertEqual(mime, "application/pdf")

            no_ext = service.upload_bytes(b"raw", "README")
            self.assertTrue(no_ext["object_key"].startswith("uploads/"))
            self.assertTrue(no_ext["object_key"].endswith(".bin"))
            self.assertEqual(no_ext["content_type"], "application/octet-stream")

            service.put_object_bytes("images/page-1.png", b"png-v1", "image/png")
            service.put_object_bytes("images/page-1.png", b"png-v2", "image/png")
            self.assertEqual(service.get_object_bytes("images/page-1.png"), (b"png-v2", "image/png"))

            service.put_object_bytes("data/blob.unknownext", b"bytes", "application/octet-stream")
            self.assertEqual(
                service.get_object_bytes("data/blob.unknownext"),
                (b"bytes", "application/octet-stream"),
            )

    def test_get_missing_or_directory_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = LocalStorageService(tmp)
            with self.assertRaises(FileNotFoundError):
                service.get_object_bytes("documents/missing.pdf")

            service.put_object_bytes("documents/a.pdf", b"pdf", "application/pdf")
            with self.assertRaises(FileNotFoundError):
                service.get_object_bytes("documents")

    def test_atomic_write_leaves_no_temp_file_and_keeps_previous_data_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = LocalStorageService(tmp)
            service.put_object_bytes("docs/a.pdf", b"original", "application/pdf")
            docs_dir = Path(tmp) / "docs"

            with patch.object(storage.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    service.put_object_bytes("docs/a.pdf", b"corrupted", "application/pdf")

            self.assertEqual(service.get_object_bytes("docs/a.pdf")[0], b"original")
            self.assertEqual([p.name for p in docs_dir.iterdir()], ["a.pdf"])

            with patch.object(storage.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    service.put_object_bytes("docs/new.pdf", b"partial", "application/pdf")

            self.assertEqual([p.name for p in docs_dir.iterdir()], ["a.pdf"])

    def test_delete_objects_safe_on_missing_and_validates_empty_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = LocalStorageService(tmp)
            service.put_object_bytes("docs/a.pdf", b"a", "application/pdf")
            service.put_object_bytes("docs/b.pdf", b"b", "application/pdf")

            # Empty list is a no-op.
            service.delete_objects([])
            self.assertEqual(service.get_object_bytes("docs/a.pdf")[0], b"a")

            # Nonexistent key is ignored safely alongside existing key.
            service.delete_objects(["docs/a.pdf", "docs/does-not-exist.pdf"])
            with self.assertRaises(FileNotFoundError):
                service.get_object_bytes("docs/a.pdf")
            self.assertEqual(service.get_object_bytes("docs/b.pdf")[0], b"b")

            # Empty or whitespace key raises ValueError before deleting anything.
            for bad_key in ("", "   "):
                with self.assertRaises(ValueError):
                    service.delete_objects(["docs/b.pdf", bad_key])
            self.assertEqual(service.get_object_bytes("docs/b.pdf")[0], b"b")

            # Never deletes directories or the storage root.
            service.delete_objects(["docs"])
            self.assertTrue((Path(tmp) / "docs").is_dir())
            service.delete_objects(["docs/b.pdf"])
            self.assertTrue(Path(tmp).is_dir())

    def test_delete_material_objects_removes_original_and_regions_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = LocalStorageService(tmp)
            service.put_object_bytes("documents/doc1.pdf", b"pdf1", "application/pdf")
            service.put_object_bytes("materials/doc1/regions/p1.png", b"img1", "image/png")
            service.put_object_bytes("materials/doc1/regions/sub/p2.png", b"img2", "image/png")
            service.put_object_bytes("documents/doc2.pdf", b"pdf2", "application/pdf")
            service.put_object_bytes("materials/doc2/regions/keep.png", b"img3", "image/png")

            service.delete_material_objects("doc1", "documents/doc1.pdf")

            for removed in (
                "documents/doc1.pdf",
                "materials/doc1/regions/p1.png",
                "materials/doc1/regions/sub/p2.png",
            ):
                with self.assertRaises(FileNotFoundError):
                    service.get_object_bytes(removed)

            self.assertEqual(service.get_object_bytes("documents/doc2.pdf")[0], b"pdf2")
            self.assertEqual(service.get_object_bytes("materials/doc2/regions/keep.png")[0], b"img3")

            # Safe when original_key is None or regions directory does not exist.
            service.delete_material_objects("doc2", None)
            self.assertEqual(service.get_object_bytes("documents/doc2.pdf")[0], b"pdf2")
            with self.assertRaises(FileNotFoundError):
                service.get_object_bytes("materials/doc2/regions/keep.png")

            service.delete_material_objects("missing-doc", "documents/missing.pdf")

            for bad_doc_id in ("", "../escape", "a/b", "a\\b", ".."):
                with self.assertRaises(ValueError):
                    service.delete_material_objects(bad_doc_id, None)

    def test_rejects_path_traversal_and_invalid_keys(self):
        bad_keys = [
            "",
            "   ",
            ".",
            "..",
            "../outside.pdf",
            "documents/../../outside.pdf",
            "documents/../other.pdf",
            "/etc/passwd",
            "/documents/a.pdf",
            "documents\\a.pdf",
            "..\\outside.pdf",
            "documents/./a.pdf",
            "documents//a.pdf",
            "documents/",
            "documents/a.pdf\x00.png",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            service = LocalStorageService(tmp)
            for key in bad_keys:
                with self.subTest(key=key):
                    with self.assertRaises(ValueError):
                        service.put_object_bytes(key, b"x", "application/octet-stream")
                    with self.assertRaises(ValueError):
                        service.get_object_bytes(key)
                    with self.assertRaises(ValueError):
                        service.delete_objects([key])

            for bad_folder in ("", "   ", "../escape", "/outside", "a\\b", "a/../b"):
                with self.subTest(folder=bad_folder):
                    with self.assertRaises(ValueError):
                        service.upload_bytes(b"x", "a.pdf", folder=bad_folder)

    def test_blocks_symlink_escape_for_read_write_and_delete(self):
        with tempfile.TemporaryDirectory() as outer, tempfile.TemporaryDirectory() as store:
            outside_file = Path(outer) / "secret.txt"
            outside_file.write_bytes(b"secret")

            store_path = Path(store)
            (store_path / "file_link.txt").symlink_to(outside_file)
            (store_path / "dir_link").symlink_to(outer)
            (store_path / "dangling.txt").symlink_to(Path(outer) / "missing.txt")
            (store_path / "self_link").symlink_to(store_path)

            regions_dir = store_path / "materials" / "doc-sym" / "regions"
            regions_dir.mkdir(parents=True)
            (regions_dir / "escape.png").symlink_to(outside_file)

            service = LocalStorageService(store)

            for key in ("file_link.txt", "dir_link/secret.txt", "dir_link/new.txt", "dangling.txt", "self_link"):
                with self.subTest(key=key):
                    with self.assertRaises(ValueError):
                        service.get_object_bytes(key)
                    with self.assertRaises(ValueError):
                        service.put_object_bytes(key, b"overwrite", "text/plain")
                    with self.assertRaises(ValueError):
                        service.delete_objects([key])

            with self.assertRaises(ValueError):
                service.upload_bytes(b"x", "a.pdf", folder="dir_link")

            with self.assertRaises(ValueError):
                service.delete_material_objects("doc-sym", None)

            self.assertEqual(outside_file.read_bytes(), b"secret")
            self.assertFalse((Path(outer) / "new.txt").exists())

    def test_relative_dir_resolves_from_repo_root_and_factory_selects_backend(self):
        self.assertEqual(Settings(_env_file=None).local_storage_dir, "")

        default_service = create_storage_service(SimpleNamespace(local_storage_dir=""))
        self.assertIsInstance(default_service, SupabaseStorageService)

        whitespace_service = create_storage_service(SimpleNamespace(local_storage_dir="   "))
        self.assertIsInstance(whitespace_service, SupabaseStorageService)

        local_service = create_storage_service(SimpleNamespace(local_storage_dir="relative-test-dir"))
        self.assertIsInstance(local_service, LocalStorageService)
        self.assertEqual(local_service.root, (ROOT_DIR / "relative-test-dir").resolve())
        self.assertFalse(local_service.root.exists())

    def test_check_health_reports_status_without_leaking_absolute_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "storage"
            service = LocalStorageService(nested)
            ok, message = service.check_health()
            self.assertTrue(ok)
            self.assertEqual(message, "Kho tệp cục bộ sẵn sàng")
            self.assertEqual(list(nested.iterdir()), [])

            blocker = Path(tmp) / "not-a-dir"
            blocker.write_text("file", encoding="utf-8")
            bad_service = LocalStorageService(blocker)
            ok, message = bad_service.check_health()
            self.assertFalse(ok)
            self.assertNotIn(str(tmp), message)
            self.assertNotIn(str(blocker), message)

            if os.geteuid() != 0:
                readonly = Path(tmp) / "readonly"
                readonly.mkdir()
                readonly.chmod(0o555)
                try:
                    ro_service = LocalStorageService(readonly)
                    ok, message = ro_service.check_health()
                    self.assertFalse(ok)
                    self.assertNotIn(str(tmp), message)
                    self.assertNotIn(str(readonly), message)
                finally:
                    readonly.chmod(0o755)

    def test_supabase_delete_objects_handles_empty_missing_and_errors(self):
        service = SupabaseStorageService.__new__(SupabaseStorageService)
        service.settings = SimpleNamespace(supabase_storage_bucket="test-bucket")

        with patch.object(service, "_request") as request:
            service.delete_objects([])
            request.assert_not_called()

        with patch.object(service, "_request") as request:
            with self.assertRaises(ValueError):
                service.delete_objects(["documents/a.pdf", ""])
            request.assert_not_called()

        for response in (
            httpx.Response(404, json={"error": "Not found"}),
            httpx.Response(400, json={"code": "NoSuchKey"}),
            httpx.Response(404, json={"code": "NoSuchBucket"}),
        ):
            with patch.object(service, "_request", return_value=response):
                service.delete_objects(["documents/missing.pdf"])

        with patch.object(service, "_request", return_value=httpx.Response(500, json={"error": "boom"})):
            with self.assertRaises(RuntimeError):
                service.delete_objects(["documents/a.pdf"])


if __name__ == "__main__":
    unittest.main()
