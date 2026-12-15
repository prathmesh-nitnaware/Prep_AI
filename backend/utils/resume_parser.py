"""
utils/resume_parser.py — Secure, multi-format resume text extraction (.pdf, .docx, .txt).
"""
import logging
import os
import xml.etree.ElementTree as ET
import zipfile
import fitz  # Provided by pymupdf

logger = logging.getLogger(__name__)

_MAX_DOCX_XML_BYTES = 20 * 1024 * 1024  # 20MB decompression cap to prevent ZIP bombs
_MAX_DOCX_XML_PARTS = 25


def _extract_docx_text(file_path: str) -> str:
    texts = []
    total_bytes = 0
    with zipfile.ZipFile(file_path, "r") as zf:
        xml_names = [
            name for name in zf.namelist()
            if name == "word/document.xml"
            or (name.startswith("word/header") and name.endswith(".xml"))
            or (name.startswith("word/footer") and name.endswith(".xml"))
        ]
        for name in xml_names[:_MAX_DOCX_XML_PARTS]:
            info = zf.getinfo(name)
            if info.file_size > _MAX_DOCX_XML_BYTES or total_bytes + info.file_size > _MAX_DOCX_XML_BYTES:
                logger.warning("DOCX XML part exceeds safe extraction limit")
                break
            raw_xml = zf.read(name)[:_MAX_DOCX_XML_BYTES]
            total_bytes += len(raw_xml)
            root = ET.fromstring(raw_xml)
            paragraphs = []
            for p_elem in root.iter():
                if p_elem.tag.endswith("}p"):
                    runs = [t.text for t in p_elem.iter() if t.tag.endswith("}t") and t.text]
                    if runs:
                        paragraphs.append("".join(runs))
            if paragraphs:
                texts.append("\n".join(paragraphs))
    return "\n".join(texts).strip()


def _extract_txt_text(file_path: str) -> str:
    with open(file_path, "rb") as f:
        raw = f.read(10 * 1024 * 1024)
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return raw.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return ""


def _extract_pdf_text(file_path: str) -> str:
    chunks = []
    with fitz.open(file_path) as doc:
        for page in doc:
            chunks.append(page.get_text())
    return "".join(chunks).strip()


def extract_text_from_file(file_path: str) -> str:
    """Extracts readable text from .pdf, .docx, or .txt safely."""
    _, ext = os.path.splitext(str(file_path).lower())
    try:
        if ext == ".txt":
            return _extract_txt_text(file_path)
        if ext == ".docx":
            return _extract_docx_text(file_path)
        return _extract_pdf_text(file_path)
    except Exception as exc:
        logger.warning("Failed to extract resume text (%s, ext=%s)", type(exc).__name__, ext)
        return ""
