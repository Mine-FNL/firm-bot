"""Tests for shared ingest helpers and the PDF extractor.

Covers ``firm_bot/ingest/common.py`` (suffix dispatch, source-directory
walk guards, MIME fallback) and ``firm_bot/ingest/pdf.py`` (pypdf page
errors, OCR fallback, OCR page cap, empty-render guard) with a stubbed
``PdfReader`` and fake ``pytesseract`` / ``pdf2image`` modules — no
binaries or network required.

``tests/test_ingest.py`` already covers the happy-path PDF and EML
extractors; this file targets the fallback and guard branches.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from firm_bot.ingest import pdf as pdf_mod
from firm_bot.ingest.common import dispatch, mime_for, stable_doc_id, walk_source_dir

GOOD_TEXT = " ".join(["word"] * 32) + " end"


# ---- common.py: dispatch ----------------------------------------------


def _write_message(path: Path, subject: str, body: str) -> Path:
    path.write_bytes(
        f"From: a@example.com\nTo: b@example.com\nSubject: {subject}\n"
        f"Message-ID: <{subject.lower()}@example.com>\n\n{body}\n".encode()
    )
    return path


def test_dispatch_routes_supported_suffixes(tmp_path: Path) -> None:
    eml = _write_message(tmp_path / "note.eml", "Note", "Body text")
    docs = dispatch(eml)
    assert len(docs) == 1
    assert docs[0].metadata["subject"] == "Note"
    assert docs[0].metadata["extractor"] == "eml"

    upper = _write_message(tmp_path / "UPPER.EML", "Upper", "Body text")
    assert len(dispatch(upper)) == 1

    mbox = tmp_path / "inbox.mbox"
    mbox.write_bytes(
        b"From a@example.com Mon Mar  5 10:00:00 2026\n"
        b"From: a@example.com\nTo: b@example.com\nSubject: Mbox One\n"
        b"Message-ID: <mbox@example.com>\n\nBody\n"
    )
    mbox_docs = dispatch(mbox)
    assert len(mbox_docs) == 1
    assert mbox_docs[0].metadata["subject"] == "Mbox One"

    from docx import Document as DocxFile

    docx_path = tmp_path / "memo.docx"
    doc = DocxFile()
    doc.add_heading("Intro", level=1)
    doc.add_paragraph("Memo body")
    doc.save(str(docx_path))
    docx_docs = dispatch(docx_path)
    assert len(docx_docs) == 1
    assert docx_docs[0].metadata["heading"] == "Intro"
    assert docx_docs[0].metadata["extractor"] == "docx"

    assert dispatch(tmp_path / "notes.txt") == []


# ---- common.py: walk_source_dir / mime_for ----------------------------


def test_walk_source_dir_filters_hidden_and_unsupported(tmp_path: Path) -> None:
    src = tmp_path / "source"
    (src / ".git").mkdir(parents=True)
    (src / "sub").mkdir()
    (src / "a.pdf").write_bytes(b"%PDF")
    (src / "b.EML").write_text("Subject: B\n\nbody\n")
    (src / "notes.txt").write_text("ignored")
    (src / ".hidden.pdf").write_bytes(b"%PDF")
    (src / ".git" / "config.pdf").write_bytes(b"%PDF")
    (src / "sub" / "c.docx").write_bytes(b"not really a docx")

    found = sorted(p.relative_to(src).as_posix() for p in walk_source_dir(src))
    assert found == ["a.pdf", "b.EML", "sub/c.docx"]


def test_walk_source_dir_missing_directory_yields_nothing(tmp_path: Path) -> None:
    assert list(walk_source_dir(tmp_path / "does-not-exist")) == []


def test_mime_for_known_and_unknown_suffix() -> None:
    assert mime_for(Path("contract.pdf")) == "application/pdf"
    assert mime_for(Path("artifact.fb_unknown_ext")) == "application/octet-stream"


# ---- pdf.py: stubs ----------------------------------------------------


class _FakePage:
    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self._text = text
        self._error = error

    def extract_text(self) -> str:
        if self._error is not None:
            raise self._error
        return self._text


def _patch_reader(monkeypatch: pytest.MonkeyPatch, pages: list[_FakePage]) -> None:
    class _StubReader:
        def __init__(self, _path: str) -> None:
            self.pages = pages

    monkeypatch.setattr(pdf_mod, "PdfReader", _StubReader)


# ---- pdf.py: extract_pdf ----------------------------------------------


def test_extract_pdf_text_pages_are_cleaned_and_metadata_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [
        _FakePage("  Contract   terms\tand   conditions " + GOOD_TEXT + "\r\n\r\n\r\n\r\nEnd  "),
        _FakePage(GOOD_TEXT),
    ]
    _patch_reader(monkeypatch, pages)
    path = tmp_path / "contract.pdf"
    path.write_bytes(b"%PDF-1.4 stub")
    docs = pdf_mod.extract_pdf(path)
    assert len(docs) == 2
    first, second = docs
    assert first.text == "Contract terms and conditions " + GOOD_TEXT + "\n\nEnd"
    assert first.metadata == {
        "source_path": str(path),
        "source_name": "contract.pdf",
        "page": 1,
        "page_count": 2,
        "extractor": "pypdf",
    }
    assert first.doc_id == stable_doc_id(str(path), "page-1")
    assert second.metadata["page"] == 2
    assert second.text == GOOD_TEXT


def test_extract_pdf_page_error_falls_back_to_ocr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_reader(monkeypatch, [_FakePage(error=ValueError("undecodable font map"))])
    ocr_calls: list[tuple[Path, int]] = []

    def _fake_ocr(pdf_path: Path, page_index: int) -> str:
        ocr_calls.append((pdf_path, page_index))
        return GOOD_TEXT

    monkeypatch.setattr(pdf_mod, "_ocr_page", _fake_ocr)
    path = tmp_path / "scanned.pdf"
    docs = pdf_mod.extract_pdf(path)
    assert ocr_calls == [(path, 0)]
    assert len(docs) == 1
    doc = docs[0]
    assert doc.text == GOOD_TEXT
    assert doc.metadata["extractor"] == "ocr"
    assert doc.metadata["page"] == 1
    assert doc.metadata["page_count"] == 1
    assert doc.doc_id == stable_doc_id(str(path), "page-1")


def test_extract_pdf_short_page_with_low_quality_ocr_is_dropped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_reader(monkeypatch, [_FakePage("short")])
    monkeypatch.setattr(pdf_mod, "_ocr_page", lambda _path, _index: "two words")
    assert pdf_mod.extract_pdf(tmp_path / "scan.pdf") == []


def test_extract_pdf_ocr_cap_skips_extra_scanned_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _patch_reader(monkeypatch, [_FakePage(), _FakePage(), _FakePage()])
    monkeypatch.setattr(pdf_mod, "MAX_OCR_PAGES", 2)
    calls: list[int] = []

    def _fake_ocr(_pdf_path: Path, page_index: int) -> str:
        calls.append(page_index)
        return GOOD_TEXT

    monkeypatch.setattr(pdf_mod, "_ocr_page", _fake_ocr)
    path = tmp_path / "long_scan.pdf"
    with caplog.at_level("WARNING", logger="firm_bot.ingest.pdf"):
        docs = pdf_mod.extract_pdf(path)
    assert calls == [0, 1]
    assert [d.metadata["page"] for d in docs] == [1, 2]
    assert any("OCR cap (2) reached" in rec.getMessage() for rec in caplog.records)


def test_extract_pdf_ocr_failure_skips_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_reader(monkeypatch, [_FakePage()])

    def _boom(_pdf_path: Path, _page_index: int) -> str:
        raise RuntimeError("tesseract binary missing")

    monkeypatch.setattr(pdf_mod, "_ocr_page", _boom)
    assert pdf_mod.extract_pdf(tmp_path / "scan.pdf") == []


# ---- pdf.py: _ocr_page ------------------------------------------------


def _install_ocr_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    images: list[object],
    text: str,
    convert_calls: list[tuple[str, int, int, int]],
    ocr_calls: list[object],
) -> None:
    fake_pdf2image = types.ModuleType("pdf2image")
    fake_tesseract = types.ModuleType("pytesseract")

    def convert_from_path(path: str, first_page: int, last_page: int, dpi: int) -> list[object]:
        convert_calls.append((path, first_page, last_page, dpi))
        return images

    def image_to_string(image: object) -> str:
        ocr_calls.append(image)
        return text

    fake_pdf2image.convert_from_path = convert_from_path  # type: ignore[attr-defined]
    fake_tesseract.image_to_string = image_to_string  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pdf2image", fake_pdf2image)
    monkeypatch.setitem(sys.modules, "pytesseract", fake_tesseract)


def test_ocr_page_sends_one_based_page_and_returns_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    convert_calls: list[tuple[str, int, int, int]] = []
    ocr_calls: list[object] = []
    image = object()
    _install_ocr_stubs(
        monkeypatch,
        images=[image],
        text="Recognized OCR text",
        convert_calls=convert_calls,
        ocr_calls=ocr_calls,
    )
    pdf_path = tmp_path / "scan.pdf"
    out = pdf_mod._ocr_page(pdf_path, 2)
    assert out == "Recognized OCR text"
    assert convert_calls == [(str(pdf_path), 3, 3, 200)]
    assert ocr_calls == [image]


def test_ocr_page_returns_empty_when_render_produces_no_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    convert_calls: list[tuple[str, int, int, int]] = []
    ocr_calls: list[object] = []
    _install_ocr_stubs(
        monkeypatch,
        images=[],
        text="should not be used",
        convert_calls=convert_calls,
        ocr_calls=ocr_calls,
    )
    pdf_path = tmp_path / "scan.pdf"
    assert pdf_mod._ocr_page(pdf_path, 0) == ""
    assert convert_calls == [(str(pdf_path), 1, 1, 200)]
    assert ocr_calls == []
