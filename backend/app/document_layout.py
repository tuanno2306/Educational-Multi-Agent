"""Local PDF layout/OCR processing for learning materials."""

import io
import uuid
from functools import lru_cache

import tiktoken
from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import TableItem, TextItem
from pypdf import PdfReader

from app.observability import event, log_step, timed
from app.processing_timings import processing_step

LAYOUT_VERSION = "docling-text-v2"


@lru_cache(maxsize=1)
def _converter():
    options = PdfPipelineOptions(
        do_ocr=True,
        do_table_structure=True,
        generate_picture_images=False,
        generate_page_images=False,
        ocr_batch_size=5,
        layout_batch_size=5,
        table_batch_size=5,
        ocr_options=RapidOcrOptions(lang=["vi"]),
    )
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


@lru_cache(maxsize=1)
def _tokenizer():
    return tiktoken.get_encoding("cl100k_base")


def _bbox(item, page):
    if not item.prov:
        return None
    box = item.prov[0].bbox.to_top_left_origin(page.size.height)
    w, h = page.size.width, page.size.height
    return [max(0.0, min(1.0, value)) for value in (box.l / w, box.t / h, box.r / w, box.b / h)]


def _overlap_ratio(a, b):
    if not a or not b:
        return 0.0
    area = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return inter / area if area else 0.0


def _union(boxes):
    boxes = [box for box in boxes if box]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else None


def _text_chunks(items, max_tokens=512, overlap=64):
    """Chunk ordered layout text with token overlap, retaining source geometry."""
    parts, spans, length = [], [], 0
    for item in items:
        text = item["text"].strip()
        if not text:
            continue
        if parts:
            parts.append("\n")
            length += 1
        start = length
        parts.append(text)
        length += len(text)
        spans.append((start, length, item.get("bbox")))
    content = "".join(parts)
    if not content:
        return []
    enc = _tokenizer()
    tokens = enc.encode(content, disallowed_special=())
    _, offsets = enc.decode_with_offsets(tokens)
    chunks = []
    for first in range(0, len(tokens), max_tokens - overlap):
        last = min(first + max_tokens, len(tokens))
        begin = offsets[first]
        end = offsets[last] if last < len(tokens) else len(content)
        if end <= begin:
            continue
        text = content[begin:end].strip()
        if text:
            boxes = [box for start, stop, box in spans if start < end and stop > begin]
            chunks.append({"text": text, "bbox": _union(boxes), "bbox_parts": [box for box in boxes if box]})
        if last == len(tokens):
            break
    return chunks


@timed("parser.total")
def parse_pdf(data: bytes, document_id: uuid.UUID, on_progress=lambda _message: None):
    """Return text/table nodes only. OCR/layout run locally with Docling."""
    page_count = len(PdfReader(io.BytesIO(data)).pages)
    if not page_count:
        raise ValueError("PDF không có trang")
    nodes = []
    empty_pages = []
    converter = _converter()
    for first in range(1, page_count + 1, 5):
        last = min(first + 4, page_count)
        on_progress(f"Đang phân tích bố cục và OCR trang {first}–{last}/{page_count}")
        with processing_step("index.parse", items=last - first + 1, capacity=5, unit="pages"), log_step("parser.docling.batch", first_page=first, last_page=last, total_pages=page_count):
            result = converter.convert(DocumentStream(name="material.pdf", stream=io.BytesIO(data)), page_range=(first, last))
        if str(result.status).lower().split(".")[-1] != "success":
            raise ValueError(f"Docling không phân tích đầy đủ các trang {first}–{last}")
        parsed = result.document
        page_items = {page: [] for page in range(first, last + 1)}
        # Scanned pages can keep their OCR text under a PictureItem. Descend
        # into those children, but never extract or return the picture itself.
        for item, _ in parsed.iterate_items(traverse_pictures=True):
            if not isinstance(item, (TextItem, TableItem)) or not item.prov:
                continue
            page_no = item.prov[0].page_no
            if page_no in page_items and page_no in parsed.pages:
                page_items[page_no].append((item, _bbox(item, parsed.pages[page_no])))
        for page_no, items in page_items.items():
            page_nodes = []
            regions = [bbox for item, bbox in items if isinstance(item, TableItem) and bbox and (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) < 0.85]
            texts = []
            for item, bbox in items:
                if isinstance(item, TextItem):
                    if any(_overlap_ratio(bbox, region) >= 0.5 for region in regions):
                        continue
                    if item.text.strip():
                        texts.append({"text": item.text, "bbox": bbox})
                elif isinstance(item, TableItem):
                    table_text = item.export_to_markdown(doc=parsed).strip()
                    if not table_text:
                        raise ValueError(f"Không trích xuất được nội dung bảng trên trang {page_no}")
                    number = sum(1 for node in page_nodes if node["modality"] == "table_text")
                    node_id = str(uuid.uuid5(document_id, f"{LAYOUT_VERSION}:{page_no}:table_text:{number}"))
                    page_nodes.append({"node_id": node_id, "page": page_no, "modality": "table_text", "bbox": bbox, "text": table_text})
            for number, chunk in enumerate(_text_chunks(texts)):
                node_id = str(uuid.uuid5(document_id, f"{LAYOUT_VERSION}:{page_no}:text:{number}"))
                page_nodes.append({"node_id": node_id, "page": page_no, "modality": "text", **chunk})
            # Page geometry provides candidates, not asserted semantic relationships.
            page_nodes.sort(key=lambda node: ((node.get("bbox") or [0, 1, 0, 1])[1], (node.get("bbox") or [0, 1, 0, 1])[0], node["node_id"]))
            for order, node in enumerate(page_nodes):
                node["order"] = order
                neighbors = [other for other in page_nodes if other.get("modality") == "text"]
                if node.get("modality") == "text":
                    position = neighbors.index(node)
                    node["previous_node_id"] = neighbors[position - 1]["node_id"] if position else None
                    node["next_node_id"] = neighbors[position + 1]["node_id"] if position + 1 < len(neighbors) else None
            if not page_nodes:
                empty_pages.append(page_no)
            nodes.extend(page_nodes)
        on_progress(f"Đã phân tích bố cục và OCR {last}/{page_count} trang")
    if not nodes:
        raise ValueError("Không nhận diện được chữ hay bảng trong PDF")
    warning = f"Không nhận diện được nội dung ở {len(empty_pages)} trang: {', '.join(map(str, empty_pages[:20]))}" if empty_pages else None
    event("parser.output", parser="docling", pages=page_count, text_nodes=len(nodes),
          empty_pages=len(empty_pages), images_saved=0)
    return nodes, page_count, warning
