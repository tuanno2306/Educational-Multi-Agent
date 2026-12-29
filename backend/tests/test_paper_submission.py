import io
import logging
import os
import random
import struct
import subprocess
import sys
import time
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from docling.utils.locks import pypdfium2_lock
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter

from app import auth, multimodal, paper_upload
from app.main import create_app
from app.paper_upload import build_submission_pdf
from app.routers import assignments as assignments_router
from app.routers import materials as materials_router
from app.routers import student as student_router
from tests.auth_helpers import signed_in
from tests.submission_fixtures import SubmissionTestCase


def _make_image_bytes(
    size: tuple[int, int],
    *,
    fmt: str = "JPEG",
    mode: str = "RGB",
    color=(10, 80, 200),
    exif_orientation: int | None = None,
) -> bytes:
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    kwargs: dict = {}
    if exif_orientation is not None:
        exif = img.getexif()
        exif[274] = exif_orientation
        kwargs["exif"] = exif.tobytes()
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def _make_pdf_bytes(page_sizes: list[tuple[int, int]], *, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for width, height in page_sizes:
        writer.add_blank_page(width=width, height=height)
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_huge_header_png(width: int, height: int) -> bytes:
    """PNG nhỏ gọn nhưng phần đầu IHDR khai báo kích thước khổng lồ để kiểm tra chặn trước khi giải mã."""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _extract_page_image(pdf_bytes: bytes, page_index: int) -> Image.Image:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    embedded = reader.pages[page_index].images[0].data
    return Image.open(io.BytesIO(embedded))


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted_calls: list[list[str]] = []

    def put_object_bytes(self, object_key: str, data: bytes, content_type: str = "application/pdf") -> None:
        _ = content_type
        self.objects[object_key] = data

    def get_object_bytes(self, object_key: str) -> tuple[bytes, str]:
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        return self.objects[object_key], "application/pdf"

    def delete_objects(self, keys: list[str]) -> None:
        self.deleted_calls.append(list(keys))
        for key in keys:
            self.objects.pop(key, None)


class PaperUploadUnitTests(unittest.TestCase):
    def test_exif_rotation_and_downscale_to_max_2200_jpeg(self):
        # Ảnh 3000x1500: nửa trên đỏ, nửa dưới xanh; EXIF 6 (xoay 90° theo chiều kim đồng hồ)
        # Sau xoay thành dọc 1500x3000 (nửa phải đỏ, nửa trái xanh), rồi thu còn 1100x2200.
        img = Image.new("RGB", (3000, 1500), (20, 40, 220))
        img.paste(Image.new("RGB", (3000, 750), (220, 30, 30)), (0, 0))
        exif = img.getexif()
        exif[274] = 6
        raw = io.BytesIO()
        img.save(raw, format="JPEG", quality=95, exif=exif.tobytes())

        pdf_bytes = build_submission_pdf([("xoay.jpg", raw.getvalue())])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 1)
        box = reader.pages[0].mediabox
        self.assertEqual((round(float(box.width)), round(float(box.height))), (1100, 2200))

        embedded = _extract_page_image(pdf_bytes, 0)
        self.assertEqual(embedded.format, "JPEG")
        self.assertEqual(embedded.size, (1100, 2200))
        # Nửa trên cũ (đỏ) sau xoay 90° CW nằm bên phải; nửa dưới cũ (xanh) nằm bên trái.
        left_px = embedded.getpixel((200, 1100))
        right_px = embedded.getpixel((900, 1100))
        self.assertGreater(right_px[0], 180)
        self.assertLess(right_px[2], 80)
        self.assertGreater(left_px[2], 180)
        self.assertLess(left_px[0], 80)

    def test_transparent_png_palette_and_webp_composite_on_white(self):
        rgba_png = Image.new("RGBA", (200, 100), (255, 0, 0, 0))
        rgba_png.paste(Image.new("RGBA", (100, 100), (0, 0, 240, 255)), (100, 0))
        png_buf = io.BytesIO()
        rgba_png.save(png_buf, format="PNG")

        pal_png = Image.new("P", (200, 100), 0)
        pal_png.putpalette([255, 0, 0, 0, 180, 0] + [0] * (768 - 6))
        pal_png.paste(1, (100, 0, 200, 100))
        pal_buf = io.BytesIO()
        pal_png.save(pal_buf, format="PNG", transparency=0)

        webp_buf = io.BytesIO()
        rgba_png.save(webp_buf, format="WEBP", lossless=True)

        pdf_bytes = build_submission_pdf([
            ("rgba.png", png_buf.getvalue()),
            ("palette.png", pal_buf.getvalue()),
            ("alpha.webp", webp_buf.getvalue()),
        ])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 3)

        for idx, expected_opaque_channel in ((0, 2), (1, 1), (2, 2)):
            page_img = _extract_page_image(pdf_bytes, idx)
            self.assertEqual(page_img.mode, "RGB")
            transparent_px = page_img.getpixel((40, 50))
            opaque_px = page_img.getpixel((150, 50))
            # Vùng trong suốt phải chuyển sang nền trắng.
            self.assertTrue(all(c >= 245 for c in transparent_px), f"page {idx}: {transparent_px}")
            self.assertGreater(opaque_px[expected_opaque_channel], 150, f"page {idx}: {opaque_px}")

    def test_merges_pdf_and_images_in_exact_order(self):
        img1 = _make_image_bytes((300, 200), fmt="JPEG", color=(200, 20, 20))
        mid_pdf = _make_pdf_bytes([(400, 500), (450, 550)])
        img2 = _make_image_bytes((240, 320), fmt="WEBP", color=(20, 200, 20))

        pdf_bytes = build_submission_pdf([
            ("trang1.jpg", img1),
            ("giua.pdf", mid_pdf),
            ("cuoi.webp", img2),
        ])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        sizes = [(round(float(p.mediabox.width)), round(float(p.mediabox.height))) for p in reader.pages]
        self.assertEqual(sizes, [(300, 200), (400, 500), (450, 550), (240, 320)])

    def test_detects_by_content_and_rejects_spoofed_extensions(self):
        real_png = _make_image_bytes((120, 120), fmt="PNG")
        real_pdf = _make_pdf_bytes([(200, 300)])
        # Nội dung thật là PNG/PDF dù đuôi bị đổi vẫn ghép thành công.
        merged = build_submission_pdf([("doi-duoi.pdf", real_png), ("doi-duoi.jpg", real_pdf)])
        self.assertEqual(len(PdfReader(io.BytesIO(merged)).pages), 2)

        gif_buf = io.BytesIO()
        Image.new("RGB", (40, 40), (10, 20, 30)).save(gif_buf, format="GIF")
        for spoofed in (
            ("gia.jpg", b"khong phai anh"),
            ("gia.pdf", b"<html>not a pdf</html>"),
            ("gia.png", gif_buf.getvalue()),
        ):
            with self.subTest(name=spoofed[0]):
                with self.assertRaises(ValueError) as ctx:
                    build_submission_pdf([("hop-le.png", real_png), spoofed])
                self.assertIn("Tệp thứ 2", str(ctx.exception))

    def test_rejects_21_pages_corrupt_files_and_encrypted_pdf(self):
        pdf_20 = _make_pdf_bytes([(200, 200)] * 20)
        self.assertEqual(len(PdfReader(io.BytesIO(build_submission_pdf([("du.pdf", pdf_20)]))).pages), 20)

        one_img = _make_image_bytes((100, 100), fmt="JPEG")
        with self.assertRaises(ValueError) as ctx:
            build_submission_pdf([("20trang.pdf", pdf_20), ("them.jpg", one_img)])
        self.assertIn("20", str(ctx.exception))
        self.assertIn("tệp thứ 2", str(ctx.exception))

        pdf_11 = _make_pdf_bytes([(200, 200)] * 11)
        pdf_10 = _make_pdf_bytes([(200, 200)] * 10)
        with self.assertRaises(ValueError) as ctx:
            build_submission_pdf([("a.pdf", pdf_11), ("b.pdf", pdf_10)])
        self.assertIn("tệp thứ 2", str(ctx.exception))

        encrypted = _make_pdf_bytes([(200, 200)], password="secret")
        with self.assertRaises(ValueError) as ctx:
            build_submission_pdf([("ok.jpg", one_img), ("khoa.pdf", encrypted)])
        self.assertIn("Tệp thứ 2", str(ctx.exception))
        self.assertIn("mật khẩu", str(ctx.exception))

        # Ảnh hỏng (cắt cụt JPEG/PNG) và PDF hỏng đều báo đúng thứ tự tệp.
        valid_jpg = _make_image_bytes((400, 400), fmt="JPEG")
        valid_png = _make_image_bytes((200, 200), fmt="PNG")
        for bad in (
            ("cut.jpg", valid_jpg[: max(20, len(valid_jpg) // 3)]),
            ("cut.png", valid_png[:25]),
            ("hong.pdf", b"%PDF-1.4\nrac khong doc duoc"),
            ("rong.jpg", b""),
        ):
            with self.subTest(bad=bad[0]):
                with self.assertRaises(ValueError) as ctx:
                    build_submission_pdf([("ok.jpg", one_img), bad])
                self.assertIn("Tệp thứ 2", str(ctx.exception))

    def test_blocks_over_50m_pixels_before_decode_and_handles_decompression_bomb(self):
        # 8000x7000 = 56 triệu điểm ảnh (> 50M nhưng dưới ngưỡng 2*MAX_IMAGE_PIXELS mặc định của Pillow).
        png_56m = _make_huge_header_png(8000, 7000)
        with patch.object(Image.Image, "load", side_effect=AssertionError("Không được giải mã ảnh >50M px")):
            with self.assertRaises(ValueError) as ctx:
                build_submission_pdf([("qua-lon.png", png_56m)])
        self.assertIn("Tệp thứ 1", str(ctx.exception))

        # 20000x20000 = 400 triệu điểm ảnh -> Pillow ném DecompressionBombError -> đổi thành ValueError tiếng Việt.
        png_400m = _make_huge_header_png(20000, 20000)
        with self.assertRaises(ValueError) as ctx:
            build_submission_pdf([("bom.png", png_400m)])
        self.assertIn("Tệp thứ 1", str(ctx.exception))

        small_png = _make_image_bytes((40, 40), fmt="PNG")
        with patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(ValueError) as ctx:
                build_submission_pdf([("gioi-han.png", small_png)])
        self.assertIn("Tệp thứ 1", str(ctx.exception))

    def test_mpo_uses_first_frame_and_respects_exif_orientation(self):
        main = Image.new("RGB", (300, 400), (200, 30, 30))
        secondary = Image.new("RGB", (30, 40), (20, 40, 220))
        mpo_buf = io.BytesIO()
        main.save(mpo_buf, format="MPO", save_all=True, append_images=[secondary])

        pdf_bytes = build_submission_pdf([("a.jpg", mpo_buf.getvalue())])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 1)
        page_img = _extract_page_image(pdf_bytes, 0)
        self.assertEqual(page_img.size, (300, 400))
        px = page_img.getpixel((150, 200))
        self.assertGreater(px[0], 170)
        self.assertLess(px[2], 70)

        # MPO kèm EXIF orientation 6 (xoay 90° theo chiều kim đồng hồ).
        rot_src = Image.new("RGB", (300, 150), (20, 40, 220))
        rot_src.paste(Image.new("RGB", (300, 75), (220, 30, 30)), (0, 0))
        exif = rot_src.getexif()
        exif[274] = 6
        rot_buf = io.BytesIO()
        rot_src.save(
            rot_buf,
            format="MPO",
            save_all=True,
            append_images=[rot_src.resize((30, 15))],
            exif=exif.tobytes(),
        )
        rot_pdf = build_submission_pdf([("mpo-xoay.jpg", rot_buf.getvalue())])
        rot_reader = PdfReader(io.BytesIO(rot_pdf))
        self.assertEqual(len(rot_reader.pages), 1)
        box = rot_reader.pages[0].mediabox
        self.assertEqual((round(float(box.width)), round(float(box.height))), (150, 300))
        rot_img = _extract_page_image(rot_pdf, 0)
        left_px = rot_img.getpixel((30, 150))
        right_px = rot_img.getpixel((120, 150))
        self.assertGreater(right_px[0], 180)
        self.assertLess(right_px[2], 80)
        self.assertGreater(left_px[2], 180)
        self.assertLess(left_px[0], 80)

    def test_animated_webp_uses_only_first_frame(self):
        f1 = Image.new("RGB", (120, 80), (210, 25, 25))
        f2 = Image.new("RGB", (120, 80), (25, 210, 25))
        f3 = Image.new("RGB", (120, 80), (25, 25, 210))
        buf = io.BytesIO()
        f1.save(buf, format="WEBP", save_all=True, append_images=[f2, f3], duration=100)

        pdf_bytes = build_submission_pdf([("dong.webp", buf.getvalue())])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 1)
        px = _extract_page_image(pdf_bytes, 0).getpixel((60, 40))
        self.assertGreater(px[0], 170)
        self.assertLess(px[1], 70)
        self.assertLess(px[2], 70)

    def test_fuzzed_pdf_only_succeeds_or_raises_value_error(self):
        writer = PdfWriter()
        for i in range(3):
            writer.add_blank_page(width=200 + i * 20, height=300)
            writer.add_outline_item(title=f"Trang {i + 1}", page_number=i)
        writer.add_metadata({"/Title": "Đề kiểm tra", "/Author": "Học sinh"})
        base_buf = io.BytesIO()
        writer.write(base_buf)
        base_pdf = base_buf.getvalue()

        rng = random.Random(1)
        snippets = (b"<<", b">>", b"null ", b"[", b"/Pages ", b"1 0 R ", b"-1 ")
        pypdf_logger = logging.getLogger("pypdf")
        old_level = pypdf_logger.level
        pypdf_logger.setLevel(logging.CRITICAL)
        start = time.monotonic()
        try:
            for idx in range(1500):
                buf = bytearray(base_pdf)
                for _ in range(rng.randint(1, 4)):
                    op = rng.randrange(3)
                    if op == 0 and len(buf) > 8:
                        pos = rng.randrange(8, len(buf))
                        buf[pos] = rng.randrange(256)
                    elif op == 1 and len(buf) > 10:
                        cut = rng.randrange(8, len(buf) - 1)
                        length = rng.randint(1, min(30, len(buf) - cut))
                        del buf[cut:cut + length]
                    else:
                        pos = rng.randrange(8, len(buf) + 1)
                        buf[pos:pos] = rng.choice(snippets)
                try:
                    build_submission_pdf([("fuzz.pdf", bytes(buf))])
                except ValueError:
                    pass
                except Exception as exc:
                    self.fail(f"Biến thể {idx} ném {type(exc).__name__}: {exc}")
        finally:
            pypdf_logger.setLevel(old_level)
        self.assertLess(time.monotonic() - start, 10.0)

    def test_writer_error_and_output_page_count_mismatch_raise_value_error(self):
        sample = _make_image_bytes((120, 120), fmt="PNG")

        with patch.object(paper_upload.PdfWriter, "write", side_effect=RuntimeError("write failed")):
            with self.assertRaises(ValueError) as ctx:
                build_submission_pdf([("a.png", sample)])
        self.assertIn("Không ghép được các tệp thành bài nộp", str(ctx.exception))

        fake_doc = MagicMock()
        fake_doc.__len__.return_value = 99
        with patch.object(paper_upload.pdfium, "PdfDocument", return_value=fake_doc):
            with self.assertRaises(ValueError) as ctx:
                build_submission_pdf([("a.png", sample)])
        self.assertIn("Không ghép được các tệp thành bài nộp", str(ctx.exception))
        fake_doc.close.assert_called_once_with()

        with patch.object(paper_upload.pdfium, "PdfDocument", side_effect=RuntimeError("corrupt output")):
            with self.assertRaises(ValueError) as ctx:
                build_submission_pdf([("a.png", sample)])
        self.assertIn("Không ghép được các tệp thành bài nộp", str(ctx.exception))

    def test_16bit_png_scales_to_8bit_gray_instead_of_white(self):
        img16 = Image.new("I;16", (400, 400), 40000)
        buf = io.BytesIO()
        img16.save(buf, format="PNG")

        pdf_bytes = build_submission_pdf([("16bit.png", buf.getvalue())])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 1)
        px = _extract_page_image(pdf_bytes, 0).getpixel((200, 200))
        for channel in px:
            self.assertGreaterEqual(channel, 146, f"pixel={px}")
            self.assertLessEqual(channel, 166, f"pixel={px}")

    def test_concurrent_pdfium_verify_and_render_does_not_crash(self):
        script = (
            "import io\n"
            "from concurrent.futures import ThreadPoolExecutor\n"
            "from PIL import Image\n"
            "from app.multimodal import file_parts_from_bytes\n"
            "from app.paper_upload import _verify_pdf_pages, build_submission_pdf\n"
            "imgs = []\n"
            "for i in range(4):\n"
            "    b = io.BytesIO()\n"
            "    Image.new('RGB', (600, 800), (30 * i, 100, 200)).save(b, format='JPEG', quality=80)\n"
            "    imgs.append((f'p{i}.jpg', b.getvalue()))\n"
            "pdf = build_submission_pdf(imgs)\n"
            "def work(i):\n"
            "    if i % 2 == 0:\n"
            "        _verify_pdf_pages(pdf, 4)\n"
            "    else:\n"
            "        parts = file_parts_from_bytes(pdf, 'a.pdf', 'x')\n"
            "        assert len(parts) == 8\n"
            "with ThreadPoolExecutor(max_workers=12) as pool:\n"
            "    list(pool.map(work, range(300)))\n"
        )
        backend_dir = Path(__file__).resolve().parents[1]
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"returncode={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )

    def test_pdfium_lock_released_after_errors(self):
        with self.assertRaises(Exception):
            multimodal.file_parts_from_bytes(b"not a valid pdf", "bad.pdf", "Đề")
        self.assertFalse(pypdfium2_lock.locked())

        pdf_2 = _make_pdf_bytes([(200, 300), (200, 300)])
        with self.assertRaises(ValueError):
            multimodal.file_parts_from_bytes(pdf_2, "two.pdf", "Đề", page_start=5)
        self.assertFalse(pypdfium2_lock.locked())

        with self.assertRaises(ValueError):
            paper_upload._verify_pdf_pages(b"corrupt pdf bytes", 1)
        self.assertFalse(pypdfium2_lock.locked())

    def test_file_parts_from_bytes_pdf_page_slice_labels_and_parts(self):
        pdf_3 = build_submission_pdf([
            ("p1.jpg", _make_image_bytes((200, 300), fmt="JPEG", color=(200, 20, 20))),
            ("p2.jpg", _make_image_bytes((200, 300), fmt="JPEG", color=(20, 200, 20))),
            ("p3.jpg", _make_image_bytes((200, 300), fmt="JPEG", color=(20, 20, 200))),
        ])
        for start, pages in ((None, 3), (1, 3), (2, 2)):  # để trống trang cuối là đọc tới hết tệp
            parts = multimodal.file_parts_from_bytes(pdf_3, "bai.pdf", "Bài làm", page_start=start)
            self.assertEqual(sum(part["type"] == "image_url" for part in parts), pages)
        parts = multimodal.file_parts_from_bytes(pdf_3, "bai.pdf", "Bài làm", page_start=2, page_end=3)
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[0], {"type": "text", "text": "Bài làm — trang 2:"})
        self.assertEqual(parts[1]["type"], "image_url")
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(parts[2], {"type": "text", "text": "Bài làm — trang 3:"})
        self.assertEqual(parts[3]["type"], "image_url")
        self.assertTrue(parts[3]["image_url"]["url"].startswith("data:image/jpeg;base64,"))


class PaperSubmissionApiTests(SubmissionTestCase):
    patched_modules = (auth, student_router, assignments_router)

    def setUp(self) -> None:
        super().setUp()
        self.fake_storage = FakeStorage()
        for target in (student_router, assignments_router):
            p = patch.object(target, "storage_service", self.fake_storage)
            p.start()
            self.addCleanup(p.stop)
        self.app = create_app()
        self.client = TestClient(self.app)

    def _add_exam_assignment(self, *, due_at: datetime | None = None) -> UUID:
        with self.connect() as conn:
            return conn.execute(
                """
                INSERT INTO public.assignments (classroom_id, created_by, kind, title, exam_key, due_at)
                VALUES (%s, %s, 'exam', 'Đề kiểm tra', 'assignments/de.pdf', %s)
                RETURNING id
                """,
                (self.classroom, self.teacher, due_at),
            ).fetchone()["id"]

    def _student_id_of(self, submission_id: UUID) -> UUID:
        return self.row(submission_id)["student_id"]

    def test_paper_submit_flow_for_practice_and_exam_and_file_endpoints(self):
        sub_practice = self.add("assigned", name="Bé Minh")
        student1 = self._student_id_of(sub_practice)
        other_sub = self.add("assigned", name="Bé Lan")
        student2 = self._student_id_of(other_sub)

        img_bytes = _make_image_bytes((200, 150), fmt="PNG")
        pdf_bytes = _make_pdf_bytes([(300, 400)])

        with patch.object(student_router.grading_worker, "wake") as wake, signed_in(
            self.app, role="student", user_id=uuid4(), student_id=student1
        ):
            resp = self.client.post(
                f"/api/student/submissions/{sub_practice}/paper",
                files=[
                    ("files", ("trang1.png", img_bytes, "image/png")),
                    ("files", ("trang2.pdf", pdf_bytes, "application/pdf")),
                ],
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.headers.get("cache-control"), "no-store")
            body = resp.json()
            self.assertEqual(body["status"], "submitted")
            self.assertEqual(body["mode"], "paper")
            self.assertTrue(body["has_file"])
            self.assertFalse(body["is_late"])
            self.assertNotIn("file_key", body)
            wake.assert_called_once_with()

            db_row = self.row(sub_practice)
            file_key = db_row["file_key"]
            self.assertRegex(file_key, rf"^submissions/{sub_practice}/[0-9a-f]{{32}}\.pdf$")
            self.assertNotIn(file_key, resp.text)
            self.assertIn(file_key, self.fake_storage.objects)
            self.assertEqual(len(PdfReader(io.BytesIO(self.fake_storage.objects[file_key])).pages), 2)

            # GET detail của học sinh trả mode & has_file, không lộ file_key.
            detail = self.client.get(f"/api/student/submissions/{sub_practice}")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["mode"], "paper")
            self.assertTrue(detail.json()["has_file"])
            self.assertNotIn(file_key, detail.text)

            # Chủ bài tải được tệp PDF đúng header.
            file_resp = self.client.get(f"/api/student/submissions/{sub_practice}/file")
            self.assertEqual(file_resp.status_code, 200)
            self.assertEqual(file_resp.headers.get("content-type"), "application/pdf")
            self.assertEqual(file_resp.headers.get("content-disposition"), "inline")
            self.assertEqual(file_resp.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(file_resp.headers.get("cache-control"), "private, no-store")
            self.assertEqual(file_resp.content, self.fake_storage.objects[file_key])

            # Nộp lần hai -> 409, không gọi wake() thêm và không tạo tệp mới.
            second = self.client.post(
                f"/api/student/submissions/{sub_practice}/paper",
                files=[("files", ("again.png", img_bytes, "image/png"))],
            )
            self.assertEqual(second.status_code, 409)
            wake.assert_called_once_with()
            self.assertEqual(list(self.fake_storage.objects.keys()), [file_key])

        # Kiểm tra quyền ở cả 2 endpoint tệp và chi tiết bài nộp của giáo viên.
        with signed_in(self.app, role="student", user_id=uuid4(), student_id=student2):
            self.assertEqual(self.client.get(f"/api/student/submissions/{sub_practice}/file").status_code, 404)
            self.assertEqual(self.client.get(f"/api/student/submissions/{other_sub}/file").status_code, 404)
            self.assertEqual(self.client.get(f"/api/assignments/submissions/{sub_practice}/file").status_code, 403)

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            self.assertEqual(self.client.get(f"/api/student/submissions/{sub_practice}/file").status_code, 403)
            review = self.client.get(f"/api/assignments/submissions/{sub_practice}")
            self.assertEqual(review.status_code, 200)
            self.assertTrue(review.json()["has_file"])
            self.assertNotIn("file_key", review.json())
            self.assertNotIn(file_key, review.text)

            t_file = self.client.get(f"/api/assignments/submissions/{sub_practice}/file")
            self.assertEqual(t_file.status_code, 200)
            self.assertEqual(t_file.headers.get("content-type"), "application/pdf")
            self.assertEqual(t_file.headers.get("content-disposition"), "inline")
            self.assertEqual(t_file.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(t_file.headers.get("cache-control"), "private, no-store")
            self.assertEqual(t_file.content, self.fake_storage.objects[file_key])

            # Bài chưa có tệp -> 404.
            self.assertEqual(self.client.get(f"/api/assignments/submissions/{other_sub}/file").status_code, 404)

        with signed_in(self.app, role="teacher", user_id=self.other_teacher):
            self.assertEqual(self.client.get(f"/api/assignments/submissions/{sub_practice}/file").status_code, 404)

        with signed_in(self.app, role="admin", user_id=uuid4()):
            self.assertEqual(self.client.get(f"/api/assignments/submissions/{sub_practice}/file").status_code, 200)

        # Tệp biến mất trong kho -> 404 ở cả 2 endpoint.
        saved_pdf = self.fake_storage.objects.pop(file_key)
        with signed_in(self.app, role="student", user_id=uuid4(), student_id=student1):
            self.assertEqual(self.client.get(f"/api/student/submissions/{sub_practice}/file").status_code, 404)
        with signed_in(self.app, role="teacher", user_id=self.teacher):
            self.assertEqual(self.client.get(f"/api/assignments/submissions/{sub_practice}/file").status_code, 404)
        self.fake_storage.objects[file_key] = saved_pdf

        # Bài kind='exam' quá hạn vẫn nộp giấy được và đánh dấu is_late=True.
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        exam_id = self._add_exam_assignment(due_at=past)
        exam_sub = self.add("in_progress", assignment=exam_id, mode="online")
        exam_student = self._student_id_of(exam_sub)
        with patch.object(student_router.grading_worker, "wake") as wake, signed_in(
            self.app, role="student", user_id=uuid4(), student_id=exam_student
        ):
            r_exam = self.client.post(
                f"/api/student/submissions/{exam_sub}/paper",
                files=[("files", ("bai-thi.png", img_bytes, "image/png"))],
            )
            self.assertEqual(r_exam.status_code, 200, r_exam.text)
            self.assertEqual(r_exam.json()["mode"], "paper")
            self.assertTrue(r_exam.json()["is_late"])
            self.assertTrue(r_exam.json()["has_file"])
            wake.assert_called_once_with()

    def test_concurrent_submit_cleans_up_orphan_file_and_returns_409(self):
        sub_id = self.add("assigned")
        student_id = self._student_id_of(sub_id)
        img_bytes = _make_image_bytes((150, 150), fmt="PNG")
        existing_key = f"submissions/{sub_id}/first.pdf"
        self.fake_storage.objects[existing_key] = b"%PDF-1.4 first"

        original_put = self.fake_storage.put_object_bytes

        def put_while_other_device_submits(key: str, data: bytes, content_type: str = "application/pdf") -> None:
            original_put(key, data, content_type)
            with self.connect() as conn:
                conn.execute(
                    """
                    UPDATE public.submissions
                    SET status = 'submitted', mode = 'paper', file_key = %s, submitted_at = now()
                    WHERE id = %s
                    """,
                    (existing_key, sub_id),
                )
                conn.commit()

        with patch.object(self.fake_storage, "put_object_bytes", side_effect=put_while_other_device_submits), \
             patch.object(student_router.grading_worker, "wake") as wake, \
             signed_in(self.app, role="student", user_id=uuid4(), student_id=student_id):
            resp = self.client.post(
                f"/api/student/submissions/{sub_id}/paper",
                files=[("files", ("p1.png", img_bytes, "image/png"))],
            )

        self.assertEqual(resp.status_code, 409, resp.text)
        wake.assert_not_called()
        # Tệp vừa tải lên phải bị xóa, chỉ còn tệp của máy nộp trước.
        self.assertEqual(list(self.fake_storage.objects.keys()), [existing_key])
        self.assertEqual(len(self.fake_storage.deleted_calls), 1)
        self.assertEqual(self.row(sub_id)["file_key"], existing_key)

    def test_upload_limits_decompression_bomb_and_early_rejection(self):
        sub_id = self.add("assigned")
        student_id = self._student_id_of(sub_id)
        other_sub = self.add("assigned")
        other_student = self._student_id_of(other_sub)
        img_bytes = _make_image_bytes((120, 120), fmt="PNG")

        # Học sinh khác gọi -> 404 trước khi đọc tệp.
        with patch.object(paper_upload, "build_submission_pdf") as builder, signed_in(
            self.app, role="student", user_id=uuid4(), student_id=other_student
        ):
            r_other = self.client.post(
                f"/api/student/submissions/{sub_id}/paper",
                files=[("files", ("a.png", img_bytes, "image/png"))],
            )
        self.assertEqual(r_other.status_code, 404)
        builder.assert_not_called()

        with signed_in(self.app, role="student", user_id=uuid4(), student_id=student_id):
            # Vượt quá 20 tệp -> 400.
            too_many = [("files", (f"p{i}.png", img_bytes, "image/png")) for i in range(21)]
            r_many = self.client.post(f"/api/student/submissions/{sub_id}/paper", files=too_many)
            self.assertEqual(r_many.status_code, 400)

            # Vượt quá giới hạn dung lượng -> 413.
            with patch.object(paper_upload, "MAX_UPLOAD_BYTES", 500):
                r_big = self.client.post(
                    f"/api/student/submissions/{sub_id}/paper",
                    files=[("files", ("big.png", b"x" * 600, "image/png"))],
                )
            self.assertEqual(r_big.status_code, 413)

            # Ảnh > 50 triệu điểm ảnh -> 400 tiếng Việt, không phải 500.
            bomb_png = _make_huge_header_png(12000, 12000)
            r_bomb = self.client.post(
                f"/api/student/submissions/{sub_id}/paper",
                files=[("files", ("bomb.png", bomb_png, "image/png"))],
            )
            self.assertEqual(r_bomb.status_code, 400)
            self.assertIn("Tệp thứ 1", r_bomb.json()["detail"])

        self.assertEqual(self.fake_storage.objects, {})
        self.assertEqual(self.row(sub_id)["status"], "assigned")

    def test_materials_files_endpoint_blocks_submissions_keys_without_calling_storage(self):
        sub_id = self.add("submitted", mode="paper", file_key="submissions/secret/file.pdf")
        with patch.object(materials_router.storage_service, "get_object_bytes") as get_bytes, signed_in(
            self.app, role="teacher", user_id=self.other_teacher
        ):
            for path in (
                f"/api/files/submissions/{sub_id}/file.pdf",
                f"/api/files/documents/../submissions/{sub_id}/file.pdf",
                f"/api/files/documents/%2e%2e/submissions/{sub_id}/file.pdf",
                f"/api/files//submissions/{sub_id}/file.pdf",
            ):
                with self.subTest(path=path):
                    resp = self.client.get(path)
                    self.assertEqual(resp.status_code, 404, resp.text)
        get_bytes.assert_not_called()

    def test_delete_assignment_removes_submission_files_after_commit_and_logs_storage_error(self):
        asg1 = self.add_assignment()
        key1 = f"submissions/{uuid4()}/draft1.pdf"
        self.fake_storage.objects[key1] = b"%PDF-1.4 draft"
        self.add("in_progress", assignment=asg1, file_key=key1)

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            r_del = self.client.delete(f"/api/assignments/{asg1}")
        self.assertEqual(r_del.status_code, 204)
        self.assertNotIn(key1, self.fake_storage.objects)

        # Lỗi xóa kho tệp sau commit chỉ ghi log, không làm hỏng kết quả 204.
        asg2 = self.add_assignment()
        key2 = f"submissions/{uuid4()}/draft2.pdf"
        self.fake_storage.objects[key2] = b"%PDF-1.4 draft2"
        self.add("in_progress", assignment=asg2, file_key=key2)

        with patch.object(self.fake_storage, "delete_objects", side_effect=RuntimeError("storage down")), \
             self.assertLogs("eduagent", level="WARNING") as logs, \
             signed_in(self.app, role="teacher", user_id=self.teacher):
            r_del2 = self.client.delete(f"/api/assignments/{asg2}")
        self.assertEqual(r_del2.status_code, 204)
        self.assertTrue(any(str(asg2) in msg for msg in logs.output))
        with self.connect() as conn:
            remaining = conn.execute("SELECT id FROM public.assignments WHERE id = %s", (asg2,)).fetchone()
        self.assertIsNone(remaining)


if __name__ == "__main__":
    unittest.main()
