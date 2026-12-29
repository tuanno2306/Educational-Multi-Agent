import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup_storage.py"
spec = importlib.util.spec_from_file_location("backup_storage", SCRIPT)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)

DAY = 86400


class FakeBucket:
    def __init__(self, **files):
        self.data = {key: (version, data) for key, (version, data) in files.items()}
        self.reads = []
        self.broken = set()

    def files(self):
        return [(key, version, len(data)) for key, (version, data) in self.data.items()]

    def read(self, key):
        self.reads.append(key)
        if key in self.broken:
            raise OSError("mất mạng")
        return self.data[key][1]


class BackupStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.target = Path(temporary.name)

    def mirror(self, bucket, now=0.0):
        with contextlib.redirect_stderr(io.StringIO()):
            return backup.mirror(bucket, self.target, keep_days=30, now=now)

    def saved(self, key):
        path = self.target / "storage" / key
        return path.read_bytes() if path.exists() else None

    def test_downloads_only_new_or_changed_files_and_restores_damaged_copies(self):
        bucket = FakeBucket(**{"a/1.pdf": ("v1", b"mot"), "b.pdf": ("v1", b"hai")})
        self.assertEqual(self.mirror(bucket)["downloaded"], 2)
        self.assertEqual((self.saved("a/1.pdf"), self.saved("b.pdf")), (b"mot", b"hai"))
        self.assertEqual(self.mirror(bucket)["unchanged"], 2)
        bucket.data["b.pdf"] = ("v2", b"moi")
        (self.target / "storage" / "a/1.pdf").write_bytes(b"")
        bucket.reads.clear()
        self.assertEqual(self.mirror(bucket)["downloaded"], 2)
        self.assertEqual((sorted(bucket.reads), self.saved("a/1.pdf"), self.saved("b.pdf")), (["a/1.pdf", "b.pdf"], b"mot", b"moi"))

    def test_deleted_files_are_kept_for_a_while_then_removed(self):
        bucket = FakeBucket(**{"a.pdf": ("v1", b"mot"), "b.pdf": ("v1", b"hai")})
        self.mirror(bucket)
        gone = bucket.data.pop("a.pdf")
        self.mirror(bucket, now=1 * DAY)
        self.mirror(bucket, now=30 * DAY)
        self.assertEqual(self.saved("a.pdf"), b"mot")
        bucket.data["a.pdf"] = gone  # có lại thì tính lại từ đầu
        self.mirror(bucket, now=30.5 * DAY)
        bucket.data.pop("a.pdf")
        self.mirror(bucket, now=31 * DAY)
        self.assertEqual(self.mirror(bucket, now=60 * DAY)["expired"], 0)
        self.assertEqual(self.mirror(bucket, now=61 * DAY)["expired"], 1)
        self.assertEqual((self.saved("a.pdf"), self.saved("b.pdf")), (None, b"hai"))

    def test_one_failure_does_not_stop_the_rest_or_replace_a_good_copy(self):
        bucket = FakeBucket(**{"a.pdf": ("v1", b"mot"), "b.pdf": ("v1", b"hai")})
        self.mirror(bucket)
        bucket.data = {"a.pdf": ("v2", b"moi"), "b.pdf": ("v2", b"moi")}
        bucket.broken = {"a.pdf"}
        counts = self.mirror(bucket)
        self.assertEqual((counts["failed"], counts["downloaded"]), (1, 1))
        self.assertEqual((self.saved("a.pdf"), self.saved("b.pdf")), (b"mot", b"moi"))
        bucket.broken = set()
        self.assertEqual(self.mirror(bucket)["downloaded"], 1)

    def test_listing_failure_changes_nothing(self):
        bucket = FakeBucket(**{"a.pdf": ("v1", b"mot")})
        self.mirror(bucket)

        def broken_listing():
            raise OSError("mất mạng")
        bucket.files = broken_listing
        with self.assertRaises(OSError):
            self.mirror(bucket, now=99 * DAY)
        self.assertEqual(self.saved("a.pdf"), b"mot")

    def test_unsafe_keys_never_leave_the_backup_folder(self):
        for key in ("../x.pdf", "a/../../x.pdf", "/etc/x", "a//b", "a\\b"):
            with self.subTest(key=key):
                self.assertEqual(self.mirror(FakeBucket(**{key: ("v1", b"xau")}))["failed"], 1)
        self.assertEqual(json.loads((self.target / "storage-manifest.json").read_text()), {})
        self.assertFalse((self.target / "storage").exists())


if __name__ == "__main__":
    unittest.main()
