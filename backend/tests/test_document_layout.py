import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from docling_core.types.doc import PictureItem
from app import document_layout as layout


class DoclingTextTests(unittest.TestCase):
    def test_progress_tracks_five_page_batches_and_pictures_are_discarded(self):
        def result(first, last):
            items = []
            for page in range(first, last + 1):
                text = MagicMock(spec=layout.TextItem)
                text.prov = [SimpleNamespace(page_no=page)]
                text.text = f"Nội dung trang {page}"
                image = MagicMock(spec=PictureItem)
                image.prov = [SimpleNamespace(page_no=page)]
                image.get_image.side_effect = AssertionError("Must never extract images")
                items.extend([(text, 0), (image, 0)])
            doc = SimpleNamespace(pages={p: None for p in range(first, last + 1)},
                                  iterate_items=lambda **kwargs: iter(items if kwargs.get("traverse_pictures") else []))
            return SimpleNamespace(status="success", document=doc)
        converter = MagicMock()
        converter.convert.side_effect = [result(1, 5), result(6, 6)]
        progress = []
        with patch.object(layout, "PdfReader", return_value=SimpleNamespace(pages=[None] * 6)), \
             patch.object(layout, "_converter", return_value=converter), \
             patch.object(layout, "_bbox", return_value=[0, 0, 1, 1]):
            nodes, pages, warning = layout.parse_pdf(b"pdf", uuid4(), progress.append)
        self.assertEqual(pages, 6)
        self.assertIsNone(warning)
        self.assertIn("1–5/6", progress[0])
        self.assertIn("6–6/6", progress[2])
        self.assertIn("6/6", progress[-1])
        self.assertEqual([c.kwargs["page_range"] for c in converter.convert.call_args_list], [(1, 5), (6, 6)])
        self.assertEqual(len(nodes), 6)
        self.assertTrue(all(n["modality"] == "text" and "image_bytes" not in n for n in nodes))

    def test_ocr_options_keep_old_engine_and_disable_image_output(self):
        with patch.object(layout, "DocumentConverter") as converter:
            layout._converter.__wrapped__()
        options = converter.call_args.kwargs["format_options"][layout.InputFormat.PDF].pipeline_options
        self.assertFalse(options.generate_picture_images)
        self.assertFalse(options.generate_page_images)
        self.assertTrue(options.do_ocr)
        self.assertEqual(options.ocr_batch_size, 5)
        self.assertIsInstance(options.ocr_options, layout.RapidOcrOptions)
