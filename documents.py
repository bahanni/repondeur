"""Lecture de fichiers pour le contexte : .txt, .md, .pdf, .docx."""

from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path

SUPPORTED = (".txt", ".md", ".pdf", ".docx", ".csv", ".json")


def read_document(path: str | Path) -> str:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError("Cannot read PDF files: install pypdf (pip install pypdf).") from exc
        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    elif ext == ".docx":
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
        xml = re.sub(r"</w:p>", "\n", xml)
        xml = re.sub(r"<w:tab/>", "\t", xml)
        text = html.unescape(re.sub(r"<[^>]+>", "", xml))
    elif ext in SUPPORTED:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    else:
        raise RuntimeError(f"Unsupported format: {ext} (supported: {', '.join(SUPPORTED)})")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise RuntimeError("No text found in this file (scanned PDF image?).")
    return text
