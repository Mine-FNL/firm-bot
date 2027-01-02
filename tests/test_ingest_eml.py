"""Tests for the EML / mbox extractor (``firm_bot/ingest/eml.py``).

Complements ``tests/test_ingest.py`` (which covers the happy path of a
plain-text .eml) by pinning:

  - exact header metadata and the composed header block
  - missing Message-ID placeholder and Cc omission
  - quoted-printable / base64 / latin-1 decoding
  - multipart/alternative body selection and HTML stripping
  - fallbacks in ``_walk_parts`` when parts raise or lack ``get_content``
  - guard branches: unreadable .eml, failed mbox open, per-message failure

Note: ``extract_mbox`` used to drop message bodies because ``mailbox.mbox``
yields compat32 ``Message`` objects that lack ``get_content``; the extractor now
falls back to the raw payload and ``test_extract_mbox_preserves_message_bodies``
guards it. HTML-only messages are stripped on the ``get_body`` path as well.
"""

from __future__ import annotations

import email
import email.policy
from pathlib import Path
from typing import Any

import pytest

from firm_bot.ingest import eml as eml_mod
from firm_bot.ingest.common import stable_doc_id
from firm_bot.ingest.eml import (
    _msg_to_document,
    _strip_html,
    _walk_parts,
    extract_eml,
    extract_mbox,
)


def _write(tmp_path: Path, name: str, raw: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(raw)
    return path


# ---- extract_eml happy paths ------------------------------------------


def test_extract_eml_parses_headers_and_metadata(tmp_path: Path) -> None:
    raw = (
        b"From: Alice <alice@example.com>\r\n"
        b"To: Bob <bob@example.com>\r\n"
        b"Cc: Carol <carol@example.com>\r\n"
        b"Subject: Audit findings\r\n"
        b"Date: Mon, 5 Mar 2026 10:00:00 -0500\r\n"
        b"Message-ID: <abc@example.com>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        b"Line one.\r\nLine two.\r\n"
    )
    path = _write(tmp_path, "msg.eml", raw)
    docs = extract_eml(path)
    assert len(docs) == 1
    doc = docs[0]
    assert doc.text == (
        "Subject: Audit findings\n"
        "From: Alice <alice@example.com>\n"
        "To: Bob <bob@example.com>\n"
        "Cc: Carol <carol@example.com>\n"
        "Date: Thu, 05 Mar 2026 10:00:00 -0500\n"
        "Message-ID: <abc@example.com>\n"
        "\n"
        "Line one.\r\nLine two.\r\n"
    )
    assert doc.metadata == {
        "source_path": str(path),
        "source_name": "msg.eml",
        "subject": "Audit findings",
        "from": "Alice <alice@example.com>",
        "to": "Bob <bob@example.com>",
        "cc": "Carol <carol@example.com>",
        "date": "Thu, 05 Mar 2026 10:00:00 -0500",
        "message_id": "<abc@example.com>",
        "extractor": "eml",
    }
    assert doc.doc_id == stable_doc_id(str(path), "<abc@example.com>")


def test_extract_eml_without_message_id_or_cc_uses_placeholders(tmp_path: Path) -> None:
    raw = b"From: a@example.com\nTo: b@example.com\nSubject: NoId\n\nBody\n"
    path = _write(tmp_path, "noid.eml", raw)
    doc = extract_eml(path)[0]
    assert doc.text == (
        "Subject: NoId\nFrom: a@example.com\nTo: b@example.com\n"
        "Date: \nMessage-ID: (no-id)\n\nBody\n"
    )
    assert "Cc:" not in doc.text
    assert doc.metadata["message_id"] == "(no-id)"
    assert doc.metadata["cc"] == ""
    assert doc.doc_id == stable_doc_id(str(path), "(no-id)")


@pytest.mark.parametrize(
    ("content_type", "encoding", "body", "expected"),
    [
        (
            "text/plain; charset=utf-8",
            "quoted-printable",
            b"caf=C3=A9 =E2=82=AC\n",
            "café €\n",
        ),
        (
            "text/plain; charset=utf-8",
            "base64",
            b"QmFzZTY0IGVuY29kZWQgYm9keQ==\n",
            "Base64 encoded body",
        ),
        (
            "text/plain; charset=iso-8859-1",
            "8bit",
            b"caf\xe9\n",
            "café\n",
        ),
    ],
)
def test_extract_eml_decodes_transfer_encodings_and_charsets(
    tmp_path: Path,
    content_type: str,
    encoding: str,
    body: bytes,
    expected: str,
) -> None:
    raw = (
        b"Subject: Enc\n"
        + f"Content-Type: {content_type}\n".encode()
        + f"Content-Transfer-Encoding: {encoding}\n".encode()
        + b"\n"
        + body
    )
    path = _write(tmp_path, "enc.eml", raw)
    doc = extract_eml(path)[0]
    assert doc.text.endswith("\n\n" + expected)


def test_extract_eml_unknown_charset_falls_back_to_headers(tmp_path: Path) -> None:
    raw = (
        b"Subject: BadCharset\nFrom: a@example.com\n"
        b"Content-Type: text/plain; charset=x-unknown-charset\n"
        b"Content-Transfer-Encoding: 8bit\n\nHello body\n"
    )
    path = _write(tmp_path, "badcharset.eml", raw)
    docs = extract_eml(path)
    assert len(docs) == 1
    doc = docs[0]
    assert doc.text == (
        "Subject: BadCharset\nFrom: a@example.com\nTo: \nDate: \nMessage-ID: (no-id)\n\n"
    )
    assert doc.metadata["subject"] == "BadCharset"
    assert doc.metadata["from"] == "a@example.com"


def test_extract_eml_multipart_alternative_prefers_plain_text(tmp_path: Path) -> None:
    raw = (
        b"Subject: Multi\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/alternative; boundary=BB\n\n"
        b"--BB\nContent-Type: text/plain; charset=utf-8\n\nPlain body here\n"
        b"--BB\nContent-Type: text/html; charset=utf-8\n\n<p>HTML body</p>\n"
        b"--BB--\n"
    )
    path = _write(tmp_path, "multi.eml", raw)
    doc = extract_eml(path)[0]
    assert doc.text.endswith("\n\nPlain body here")
    assert "HTML body" not in doc.text
    assert doc.metadata["subject"] == "Multi"


# ---- _msg_to_document fallbacks ---------------------------------------


class _BodyWithoutContent:
    """Body object lacking ``get_content`` (exercises the line 60 guard)."""


class _MessageWithoutBodyApi:
    """Minimal Message stub with no ``get_body`` but a ``get_content``."""

    def __init__(self, headers: dict[str, str], content: str) -> None:
        self._headers = headers
        self._content = content

    def get(self, key: str, default: Any = None) -> Any:
        return self._headers.get(key, default)

    def is_multipart(self) -> bool:
        return False

    def get_content(self) -> str:
        return self._content


class _MessageWithContentlessBody:
    """Minimal Message stub whose ``get_body`` returns no content object."""

    def get(self, key: str, default: Any = None) -> Any:
        return {"Subject": "Contentless", "Message-ID": "<c@example.com>"}.get(key, default)

    def get_body(self, preferencelist: tuple[str, ...] = ("plain", "html")) -> Any:
        return _BodyWithoutContent()

    def is_multipart(self) -> bool:
        return False


def test_msg_to_document_falls_back_when_message_lacks_get_body(tmp_path: Path) -> None:
    path = tmp_path / "legacy.eml"
    msg = _MessageWithoutBodyApi(
        {"Subject": "Legacy", "From": "a@example.com", "Message-ID": "<l@example.com>"},
        "Legacy body",
    )
    doc = _msg_to_document(path, msg)  # type: ignore[arg-type]
    assert doc.text == (
        "Subject: Legacy\nFrom: a@example.com\nTo: \nDate: \n"
        "Message-ID: <l@example.com>\n\nLegacy body"
    )
    assert doc.metadata["message_id"] == "<l@example.com>"
    assert doc.metadata["source_name"] == "legacy.eml"


def test_msg_to_document_body_without_get_content_falls_back_to_walk(tmp_path: Path) -> None:
    path = tmp_path / "contentless.eml"
    msg = _MessageWithContentlessBody()
    doc = _msg_to_document(path, msg)  # type: ignore[arg-type]
    assert doc.text == (
        "Subject: Contentless\nFrom: \nTo: \nDate: \nMessage-ID: <c@example.com>\n\n"
    )
    assert doc.metadata["subject"] == "Contentless"


def test_msg_to_document_attachment_only_message_has_header_block_only(tmp_path: Path) -> None:
    raw = (
        b"Subject: Attachment only\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/mixed; boundary=XX\n\n"
        b"--XX\nContent-Type: application/pdf\n"
        b"Content-Disposition: attachment; filename=a.pdf\n\nJVBERi0=\n"
        b"--XX--\n"
    )
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    doc = _msg_to_document(tmp_path / "att.eml", msg)
    assert doc.text == ("Subject: Attachment only\nFrom: \nTo: \nDate: \nMessage-ID: (no-id)\n\n")
    assert doc.metadata["subject"] == "Attachment only"


# ---- _walk_parts ------------------------------------------------------


def test_walk_parts_multipart_prefers_plain_over_html() -> None:
    raw = (
        b"Subject: MP\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/alternative; boundary=BB\n\n"
        b"--BB\nContent-Type: text/plain; charset=utf-8\n\nPlain body here\n"
        b"--BB\nContent-Type: text/html; charset=utf-8\n\n<p>HTML body</p>\n"
        b"--BB--\n"
    )
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert _walk_parts(msg) == "Plain body here"


def test_walk_parts_multipart_falls_back_to_stripped_html() -> None:
    raw = (
        b"Subject: H\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/alternative; boundary=CC\n\n"
        b"--CC\nContent-Type: text/html; charset=utf-8\n\n"
        b"<html><head><style>p{color:red}</style>"
        b"<script>alert('bad')</script></head>"
        b"<body><p>Hello &amp; welcome</p>"
        b"<p>Line two<br>Line three<br/></p></body></html>\n"
        b"--CC--\n"
    )
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    text = _walk_parts(msg)
    assert "Hello & welcome" in text
    assert "Line two\nLine three" in text
    assert "color:red" not in text
    assert "alert('bad')" not in text
    assert "<p>" not in text
    assert "<br>" not in text


def test_walk_parts_skips_unreadable_plain_part_and_uses_html() -> None:
    raw = (
        b"Subject: Mixed\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/alternative; boundary=BB\n\n"
        b"--BB\nContent-Type: text/plain; charset=x-nope\n"
        b"Content-Transfer-Encoding: 8bit\n\nHello plain\n"
        b"--BB\nContent-Type: text/html; charset=utf-8\n\n<p>Hello html</p>\n"
        b"--BB--\n"
    )
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    result = _walk_parts(msg)
    assert "Hello html" in result
    assert "Hello plain" not in result


def test_walk_parts_returns_empty_when_html_part_undecodable() -> None:
    raw = (
        b"Subject: HB\nMIME-Version: 1.0\n"
        b"Content-Type: multipart/alternative; boundary=DD\n\n"
        b"--DD\nContent-Type: text/html; charset=x-nope\n"
        b"Content-Transfer-Encoding: 8bit\n\n<p>Bad</p>\n"
        b"--DD--\n"
    )
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert _walk_parts(msg) == ""


def test_walk_parts_singlepart_decodes_and_handles_errors() -> None:
    plain = email.message_from_bytes(
        b"Subject: P\nContent-Type: text/plain; charset=utf-8\n\nHello\n",
        policy=email.policy.default,
    )
    assert _walk_parts(plain) == "Hello\n"
    bad = email.message_from_bytes(
        b"Subject: B\nContent-Type: text/plain; charset=x-nope\n"
        b"Content-Transfer-Encoding: 8bit\n\nHi\n",
        policy=email.policy.default,
    )
    assert _walk_parts(bad) == ""


# ---- _strip_html ------------------------------------------------------


def test_strip_html_converts_tags_breaks_and_entities() -> None:
    assert _strip_html("<p>Hello &amp; world</p><br><p>Second &lt;line&gt;</p>") == (
        " Hello & world\n\n\n Second <line>\n\n"
    )


def test_strip_html_removes_style_and_script_blocks() -> None:
    out = _strip_html("<style>p { color: red; }</style><p>ok</p><script>evil()</script>")
    assert out == "  ok\n\n "


# ---- extract_eml guard branches ---------------------------------------


def test_extract_eml_missing_file_returns_empty(tmp_path: Path) -> None:
    assert extract_eml(tmp_path / "missing.eml") == []


def test_extract_eml_directory_path_returns_empty(tmp_path: Path) -> None:
    assert extract_eml(tmp_path) == []


# ---- extract_mbox -----------------------------------------------------

MBOX_RAW = (
    b"From alice@example.com Mon Mar  5 10:00:00 2026\n"
    b"From: alice@example.com\nTo: bob@example.com\nSubject: First\n"
    b"Date: Mon, 5 Mar 2026 10:00:00 -0500\nMessage-ID: <one@example.com>\n\n"
    b"First body\n"
    b"\nFrom bob@example.com Mon Mar  5 10:05:00 2026\n"
    b"From: bob@example.com\nTo: alice@example.com\nSubject: Second\n"
    b"Message-ID: <two@example.com>\n\nSecond body\n"
)


def test_extract_mbox_parses_each_message_headers(tmp_path: Path) -> None:
    path = _write(tmp_path, "inbox.mbox", MBOX_RAW)
    docs = extract_mbox(path)
    assert len(docs) == 2
    assert [d.metadata["subject"] for d in docs] == ["First", "Second"]
    assert [d.metadata["message_id"] for d in docs] == [
        "<one@example.com>",
        "<two@example.com>",
    ]
    assert docs[0].metadata["from"] == "alice@example.com"
    assert docs[0].metadata["to"] == "bob@example.com"
    assert docs[0].metadata["extractor"] == "eml"
    assert "Subject: First" in docs[0].text
    assert "Subject: Second" in docs[1].text
    assert docs[0].doc_id != docs[1].doc_id
    assert docs[0].doc_id == stable_doc_id(str(path), "<one@example.com>")


def test_extract_mbox_open_failure_returns_empty(tmp_path: Path) -> None:
    # A directory path makes ``mailbox.mbox`` raise IsADirectoryError.
    assert extract_mbox(tmp_path) == []


def test_extract_mbox_skips_message_that_fails_to_convert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _write(tmp_path, "inbox.mbox", MBOX_RAW)
    original = eml_mod._msg_to_document

    def _fail_first(p: Path, msg: Any) -> Any:
        if msg.get("Subject", "") == "First":
            raise ValueError("simulated conversion failure")
        return original(p, msg)

    monkeypatch.setattr(eml_mod, "_msg_to_document", _fail_first)
    with caplog.at_level("WARNING", logger="firm_bot.ingest.eml"):
        docs = extract_mbox(path)
    assert len(docs) == 1
    assert docs[0].metadata["subject"] == "Second"
    assert any("mbox message 0" in rec.getMessage() for rec in caplog.records)


def test_extract_mbox_preserves_message_bodies(tmp_path: Path) -> None:
    """Regression: compat32 mbox messages expose no ``get_content``, so the
    body was dropped and only the header block survived."""

    path = _write(tmp_path, "inbox.mbox", MBOX_RAW)
    docs = extract_mbox(path)
    assert len(docs) == 2
    assert "First body" in docs[0].text
    assert "Second body" in docs[1].text


def test_extract_eml_html_only_message_is_stripped_to_text(tmp_path: Path) -> None:
    """Regression: the ``get_body`` path returned raw HTML markup."""

    raw = (
        b"From: Alice <alice@example.com>\r\n"
        b"To: Bob <bob@example.com>\r\n"
        b"Subject: HTML only\r\n"
        b"Date: Mon, 5 Mar 2026 10:00:00 -0500\r\n"
        b"Message-ID: <html@example.com>\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n"
        b"\r\n"
        b"<html><head><style>p{color:red}</style></head>"
        b"<body><p>Hello <b>world</b></p></body></html>\r\n"
    )
    path = _write(tmp_path, "html.eml", raw)
    (doc,) = extract_eml(path)
    body = doc.text.split("\n\n", 1)[1]
    assert "Hello" in body
    assert "world" in body
    assert "<" not in body
    assert "color:red" not in body
