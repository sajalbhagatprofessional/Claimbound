import importlib
import multiprocessing
import sys
import time

import pytest

from claimbound.extract import (
    MIN_TEXT_CHARS,
    ExtractionError,
    ExtractionTooShort,
    HtmlExtractor,
    PdfExtractor,
    TextExtractor,
    UnsupportedContent,
    extract_page,
    run_in_worker,
    select_extractor,
)

LONG = "Tables need regular compaction to stay fast and small in daily use. "
HTML_SAMPLE = (
    "<!doctype html><html><head><title>Saved HTML sample</title>"
    '<link rel="canonical" href="https://example.org/canonical">'
    '<meta property="article:published_time" content="2026-01-02T10:00:00Z">'
    "</head><body><nav>NAVIGATION_ONLY</nav><article><h1>Saved HTML sample</h1>"
    f"<p>{LONG}</p><p>{LONG} Further detail follows here with numbers like 42 percent.</p>"
    "</article><footer>FOOTER_ONLY</footer></body></html>"
).encode()
PDF_TEXT = (LONG * 4).strip()
HTML_URL = "https://example.org/page"


def pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(text: str, title: str = "Sample PDF") -> bytes:
    escaped = pdf_escape(text)
    lines = [escaped[index : index + 70] for index in range(0, len(escaped), 70)]
    content = (
        "BT\n/F1 11 Tf\n72 760 Td\n14 TL\n"
        + "".join(f"({line}) Tj T*\n" for line in lines)
        + "ET\n"
    ).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(content)).encode("ascii")
        + b" >>\nstream\n"
        + content
        + b"endstream",
    ]
    if title:
        objects.append(b"<< /Title (" + pdf_escape(title).encode("latin-1") + b") >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    trailer = f"<< /Size {len(objects) + 1} /Root 1 0 R"
    if title:
        trailer += " /Info 6 0 R"
    trailer += " >>"
    out += f"trailer\n{trailer}\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    return bytes(out)


def test_html_extractor_reads_sample_text_and_metadata():
    extractor = HtmlExtractor()
    assert extractor.accepts("text/html")
    assert extractor.accepts("text/html; charset=utf-8")
    assert extractor.accepts("application/xhtml+xml")
    assert not extractor.accepts("application/pdf")
    assert not extractor.accepts("text/plain")

    result = extractor.extract(HTML_SAMPLE, HTML_URL)
    assert "regular compaction" in result.text
    assert "42 percent" in result.text
    assert "NAVIGATION_ONLY" not in result.text
    assert "FOOTER_ONLY" not in result.text
    assert len(result.text.strip()) >= MIN_TEXT_CHARS
    assert result.title == "Saved HTML sample"
    assert result.published_at == "2026-01-02"
    assert result.canonical_url == "https://example.org/canonical"


def test_html_extractor_does_not_invent_a_canonical_link():
    body = (
        "<html><head><title>No Canonical</title></head><body><article><p>"
        + (LONG * 4)
        + "</p></article></body></html>"
    ).encode("utf-8")
    result = HtmlExtractor().extract(body, HTML_URL)
    assert result.title == "No Canonical"
    assert result.canonical_url is None


def test_pdf_extractor_reads_sample_text_and_title():
    extractor = PdfExtractor()
    assert extractor.accepts("application/pdf")
    assert extractor.accepts("application/pdf; charset=binary")
    assert not extractor.accepts("text/html")

    result = extractor.extract(make_pdf(PDF_TEXT), "https://example.org/paper.pdf")
    assert "regular compaction" in result.text
    assert "daily use" in result.text
    assert len(result.text.strip()) >= MIN_TEXT_CHARS
    assert result.title == "Sample PDF"
    assert result.published_at is None
    assert result.canonical_url is None


def test_pdf_extractor_reports_a_broken_pdf_cleanly():
    with pytest.raises(ExtractionError, match="could not extract PDF"):
        PdfExtractor().extract(b"%PDF-1.4\nthis is not a PDF", "https://example.org/broken.pdf")


def test_text_extractor_returns_plain_text_unchanged():
    extractor = TextExtractor()
    assert extractor.accepts("text/plain")
    assert extractor.accepts("text/plain; charset=utf-8")
    assert not extractor.accepts("text/html")

    body = ("Plain text line one.\nLine two has caf\u00e9.\n" * 10).encode("utf-8")
    result = extractor.extract(body, "https://example.org/notes.txt")
    assert result.text == body.decode("utf-8")
    assert result.title is None
    assert result.published_at is None
    assert result.canonical_url is None


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("text/html", HtmlExtractor),
        ("text/html; charset=utf-8", HtmlExtractor),
        ("application/pdf", PdfExtractor),
        ("text/plain", TextExtractor),
        ("application/xml", None),
        ("", None),
        (None, None),
    ],
)
def test_select_extractor_matches_the_content_type(content_type, expected):
    extractor = select_extractor(content_type)
    assert (type(extractor) if extractor is not None else None) is expected


def test_extract_page_runs_html_in_a_worker_process():
    result = extract_page(HTML_SAMPLE, "text/html", HTML_URL, timeout_seconds=30)
    assert "regular compaction" in result.text
    assert result.title == "Saved HTML sample"
    assert result.canonical_url == "https://example.org/canonical"


def test_extract_page_runs_pdf_in_a_worker_and_broken_pdf_fails_cleanly():
    result = extract_page(
        make_pdf(PDF_TEXT), "application/pdf", "https://example.org/paper.pdf", timeout_seconds=30
    )
    assert "regular compaction" in result.text
    assert len(result.text.strip()) >= MIN_TEXT_CHARS

    with pytest.raises(ExtractionError, match="could not extract PDF"):
        extract_page(
            b"%PDF-1.4\nthis is not a PDF",
            "application/pdf",
            "https://example.org/broken.pdf",
            timeout_seconds=30,
        )


def test_extract_page_rejects_unsupported_content_types():
    with pytest.raises(UnsupportedContent, match="application/xml"):
        extract_page(b"<x/>", "application/xml", "https://example.org/data")


def test_extract_page_marks_short_text_unsupported_and_mentions_the_browser():
    with pytest.raises(ExtractionTooShort, match="browser") as caught:
        extract_page(b"Too short to be a useful page.", "text/plain", "https://example.org/short")
    assert "200" in str(caught.value)


def test_worker_stops_an_extractor_that_never_finishes(tmp_path, monkeypatch):
    module_name = "slow_extractor_for_claimbound_test"
    (tmp_path / f"{module_name}.py").write_text(
        "import time\n\n"
        "class SlowExtractor:\n"
        "    def accepts(self, content_type):\n"
        "        return True\n\n"
        "    def extract(self, body, url):\n"
        "        time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    sys.modules.pop(module_name, None)
    module = importlib.import_module(module_name)
    started = time.monotonic()
    try:
        with pytest.raises(ExtractionError, match="timed out"):
            run_in_worker(
                module.SlowExtractor(),
                b"data",
                "https://example.org/",
                timeout_seconds=1.0,
            )
    finally:
        sys.modules.pop(module_name, None)
    assert time.monotonic() - started < 8
    assert not any(process.is_alive() for process in multiprocessing.active_children())
