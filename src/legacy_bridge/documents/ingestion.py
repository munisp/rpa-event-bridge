from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

from ..config import DocumentsConfig


class DocumentInputError(ValueError):
    pass


@dataclass
class PreparedDocument:
    source_path: Path
    sha256: str
    source_format: str
    media_type: str
    page_count: int
    pdf_path: Path | None = None
    page_texts: list[str] = field(default_factory=list)
    pages_requiring_ocr: list[int] = field(default_factory=list)
    embedded_images: list[Path] = field(default_factory=list)
    direct_text: str = ""
    direct_structured: dict = field(default_factory=dict)


class DocumentPreparer:
    """Sniffs real file formats and prepares PDF, DOCX, and legacy DOC inputs."""

    def __init__(self, config: DocumentsConfig):
        self.config = config

    async def prepare(self, path: Path, work_dir: Path) -> PreparedDocument:
        return await asyncio.to_thread(self._prepare, path, work_dir)

    def _prepare(self, path: Path, work_dir: Path) -> PreparedDocument:
        size = path.stat().st_size
        if size == 0:
            raise DocumentInputError("Document is empty")
        if size > self.config.max_file_bytes:
            raise DocumentInputError(f"Document exceeds {self.config.max_file_bytes} bytes")
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if content.startswith(b"%PDF-"):
            return self._pdf(path, digest, "pdf", "application/pdf")
        if content.startswith(b"PK\x03\x04"):
            return self._docx(path, digest, work_dir)
        if content.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
            pdf_path = self.convert_word(path, work_dir)
            prepared = self._pdf(pdf_path, digest, "doc", "application/msword")
            prepared.source_path = path
            return prepared
        raise DocumentInputError("Unsupported document signature; expected PDF, DOCX, or OLE DOC")

    def _pdf(self, path: Path, digest: str, source_format: str, media_type: str) -> PreparedDocument:
        try:
            reader = PdfReader(str(path), strict=False)
        except Exception as exc:
            raise DocumentInputError("Document cannot be parsed as PDF") from exc
        if reader.is_encrypted:
            raise DocumentInputError("Encrypted PDFs require an approved decryption step")
        pages = len(reader.pages)
        if pages > self.config.max_pages:
            raise DocumentInputError(f"PDF exceeds {self.config.max_pages} pages")
        texts: list[str] = []
        requiring_ocr: list[int] = []
        for index, page in enumerate(reader.pages):
            try:
                text = (page.extract_text() or "").strip()
            except Exception:
                text = ""
            texts.append(text)
            if len(text) < self.config.min_page_text_chars:
                requiring_ocr.append(index + 1)
        return PreparedDocument(
            source_path=path, sha256=digest, source_format=source_format,
            media_type=media_type, page_count=pages, pdf_path=path,
            page_texts=texts, pages_requiring_ocr=requiring_ocr,
        )

    def _docx(self, path: Path, digest: str, work_dir: Path) -> PreparedDocument:
        try:
            archive = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise DocumentInputError("DOCX container is invalid") from exc
        with archive:
            names = set(archive.namelist())
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise DocumentInputError("ZIP document is not a DOCX word-processing file")
            total_size = sum(item.file_size for item in archive.infolist())
            if total_size > self.config.max_file_bytes * 2:
                raise DocumentInputError("DOCX uncompressed content exceeds the configured limit")
            text, structured = self._word_xml(archive)
            image_dir = work_dir / "embedded-images"
            images: list[Path] = []
            for name in sorted(names):
                if not name.startswith("word/media/") or not name.lower().endswith((".png", ".jpg", ".jpeg")):
                    continue
                image_dir.mkdir(parents=True, exist_ok=True)
                destination = image_dir / f"image-{len(images) + 1}{Path(name).suffix.lower()}"
                destination.write_bytes(archive.read(name))
                images.append(destination)
        return PreparedDocument(
            source_path=path, sha256=digest, source_format="docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            page_count=1, page_texts=[text], direct_text=text,
            pages_requiring_ocr=[1] if len(text) < self.config.min_text_chars else [],
            embedded_images=images, direct_structured=structured,
        )

    @staticmethod
    def _word_xml(archive: zipfile.ZipFile) -> tuple[str, dict]:
        namespace = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        lines: list[str] = []
        tables: list[list[list[str]]] = []
        names = ["word/document.xml"]
        names += sorted(name for name in archive.namelist() if name.startswith(("word/header", "word/footer")) and name.endswith(".xml"))
        for name in names:
            root = ElementTree.fromstring(archive.read(name))
            for paragraph in root.findall(".//w:p", namespace):
                value = "".join(node.text or "" for node in paragraph.findall(".//w:t", namespace)).strip()
                if value:
                    lines.append(value)
            for table in root.findall(".//w:tbl", namespace):
                rows: list[list[str]] = []
                for row in table.findall("./w:tr", namespace):
                    cells = []
                    for cell in row.findall("./w:tc", namespace):
                        value = " ".join(
                            "".join(node.text or "" for node in paragraph.findall(".//w:t", namespace)).strip()
                            for paragraph in cell.findall(".//w:p", namespace)
                        ).strip()
                        cells.append(value)
                    if any(cells):
                        rows.append(cells)
                        lines.append(": ".join(cells) if len(cells) == 2 else " | ".join(cells))
                if rows:
                    tables.append(rows)
        return "\n".join(lines).strip(), {"tables": tables, "word_parts": names}

    def convert_word(self, path: Path, work_dir: Path) -> Path:
        binary = shutil.which(self.config.libreoffice_binary)
        if not binary:
            raise DocumentInputError("Word layout conversion requires the configured LibreOffice binary")
        output_dir = work_dir / "word-render"
        profile = work_dir / "libreoffice-profile"
        output_dir.mkdir(parents=True, exist_ok=True)
        profile.mkdir(parents=True, exist_ok=True)
        command = [
            binary, "--headless", "--nologo", "--nodefault", "--nolockcheck",
            f"-env:UserInstallation={profile.resolve().as_uri()}",
            "--convert-to", "pdf", "--outdir", str(output_dir), str(path),
        ]
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=self.config.word_conversion_timeout_seconds,
                check=False, env={"HOME": str(work_dir), "PATH": os.environ.get("PATH", "")},
            )
        except subprocess.TimeoutExpired as exc:
            raise DocumentInputError("Word-to-PDF conversion timed out") from exc
        output = output_dir / f"{path.stem}.pdf"
        if completed.returncode != 0 or not output.is_file():
            raise DocumentInputError("LibreOffice could not convert the Word document")
        return output

    async def ensure_pdf(self, prepared: PreparedDocument, work_dir: Path) -> Path:
        if prepared.pdf_path is not None:
            return prepared.pdf_path
        pdf_path = await asyncio.to_thread(self.convert_word, prepared.source_path, work_dir)
        rendered = await asyncio.to_thread(self._pdf, pdf_path, prepared.sha256, prepared.source_format, prepared.media_type)
        prepared.pdf_path = pdf_path
        prepared.page_count = rendered.page_count
        prepared.page_texts = rendered.page_texts
        prepared.pages_requiring_ocr = rendered.pages_requiring_ocr
        return pdf_path
