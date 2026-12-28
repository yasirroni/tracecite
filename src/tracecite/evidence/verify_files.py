"""Verify the quotations in Markdown, LaTeX, and Jupytext percent-format files."""

from __future__ import annotations

import os
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .verify import (
    SOURCE_MARK,
    CitationIssue,
    QuoteVerification,
    is_remote,
    opens_with_quote_mark,
    split_quotations,
    verify_markdown,
    verify_quote,
)

_CELL_RE = re.compile(r"^# ?%%(?P<title>.*)$")
_MARKDOWN_CELL_RE = re.compile(r"\[(?:markdown|md)\]")

_TEX_COMMENT_RE = re.compile(r"(?<!\\)%.*")
_TEX_QUOTE_RE = re.compile(
    r"\\begin\{(?P<name>quote|quotation)\}(?P<body>.*?)\\end\{(?P=name)\}(?P<after>[^\n]*)",
    re.DOTALL,
)
_TEX_CITE_RE = re.compile(
    r"\\[A-Za-z]*cite[A-Za-z]*\*?\s*(?P<notes>(?:\[[^\]]*\]\s*)*)\{(?P<keys>[^}]*)\}"
)
# The text before a quote block ends at a blank line or at another environment.
_TEX_PARAGRAPH_END_RE = re.compile(r"\n[^\S\n]*\n|\\(?:begin|end)\{[^}]*\}")
_TEX_PAGE_RE = re.compile(
    r"(?:^(?=[\d\s\u2013-]+$)|\bpp?\.?\s*)(?P<first>\d+)(?:\s*[-\u2013]+\s*(?P<last>\d+))?"
)
_TEX_PDF_PAGE_RE = re.compile(rf"\bPDF\s+{_TEX_PAGE_RE.pattern}", re.IGNORECASE)
_TEX_TEXT = [
    (re.compile(pattern), text)
    for pattern, text in (
        (r"\\(?:l?dots|textellipsis)\b\s*", "\u2026"),
        (r"\\(?:emph|text[a-z]+)\s*(?=\{)", ""),
        (r"\\times\b\s*", "\u00d7"),
        (r"~|\\[\\,;: ]", " "),
        (r"(?<!\\)[{}$]", ""),
        (r"\\([%&$#_{}])", r"\1"),
        ("---", "\u2014"),
        ("--", "\u2013"),
        ("``", "\u201c"),
        ("''", "\u201d"),
        ("`", "\u2018"),
    )
]

_BIB_ENTRY_RE = re.compile(r"^\s*@\w+\s*\{\s*(?P<key>[^\s,]+)\s*,", re.MULTILINE)
_BIB_FILE_RE = re.compile(r"^\s*file\s*=\s*(?P<value>.*)$", re.MULTILINE)
_PDF_NAME_RE = re.compile(r"[^/\\:;{}\"]+\.pdf\b", re.IGNORECASE)


@dataclass
class FileVerification:
    path: Path
    quotes: list[QuoteVerification] = field(default_factory=list)
    citation_issues: list[CitationIssue] = field(default_factory=list)


def verify_files(
    conn, paths: Iterable[Path], root: Path, *, bib_paths: Sequence[Path] = ()
) -> list[FileVerification]:
    """Verify the quotations in each file; none of the files is changed."""
    root = Path(root).resolve()
    library = _load_library(conn, bib_paths) if bib_paths else None
    results = []
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix.lower() == ".tex":
            quotes = [
                _verify_tex_quote(conn, quote, library, path)
                for quote in _tex_quotes(text)
            ]
            result = FileVerification(path, quotes)
        else:
            lines = enumerate(text.splitlines(), start=1)
            if path.suffix.lower() == ".py":
                lines = _markdown_cells(lines)
            report = verify_markdown(conn, lines, path.resolve().parent, root)
            result = FileVerification(
                path, report.quote_results, _unreported_issues(report)
            )
        result.quotes = [_locate(conn, quote) for quote in result.quotes]
        results.append(result)
    return results


def files_under(paths: Iterable[Path], extensions: Sequence[str]) -> Iterator[Path]:
    """Yield the given files and those in the given directories, by extension.

    Hidden directories, such as ``.git`` and ``.venv``, are not searched.
    """
    suffixes = {f".{extension}" for extension in extensions}
    for path in paths:
        if path.is_dir():
            for folder, folders, names in os.walk(path):
                folders[:] = sorted(f for f in folders if not f.startswith("."))
                for name in sorted(names):
                    if Path(name).suffix.lower() in suffixes:
                        yield Path(folder, name)
        elif not path.exists():
            raise FileNotFoundError(f"file does not exist: {path}")
        elif path.suffix.lower() in suffixes:
            yield path


def _unreported_issues(report) -> list[CitationIssue]:
    """Return the broken page citations that no failed quotation already reports.

    Links that do not name a page of a local file are ordinary Markdown.
    """
    quoted = {quote.citation_key for quote in report.quote_results}
    return [
        issue
        for issue in report.citation_issues
        if issue.key in report.definitions
        and not is_remote(report.definitions[issue.key].path)
        and issue.key not in quoted
    ]


def _locate(conn, quote: QuoteVerification) -> QuoteVerification:
    """Say on which other page a quotation missing from its cited page occurs."""
    if quote.source_path is None or quote.status in {"exact", "normalised"}:
        return quote
    for (page,) in conn.execute(
        "SELECT physical_page FROM pages JOIN sources USING (source_pk) "
        "WHERE path = ? ORDER BY physical_page",
        (quote.source_path,),
    ).fetchall():
        found = verify_quote(conn, quote.source_path, page, quote.quote)
        if found.status != "not-found":
            details = filter(None, (quote.detail, f"found on PDF p. {page}"))
            return replace(quote, detail="; ".join(details))
    return quote


def _markdown_cells(lines: Iterable[tuple[int, str]]) -> Iterator[tuple[int, str]]:
    """Yield the uncommented Markdown cells of a percent-format script."""
    in_markdown = False
    for number, line in lines:
        if cell := _CELL_RE.match(line):
            in_markdown = bool(_MARKDOWN_CELL_RE.search(cell.group("title")))
            yield number, ""
        elif in_markdown and line.startswith("#"):
            yield number, line[1:].removeprefix(" ")


@dataclass(frozen=True)
class _TexCitation:
    key: str
    first: int | None
    last: int | None
    pdf_page: bool


@dataclass(frozen=True)
class _TexQuote:
    text: str
    line: int
    marked: bool
    citations: list[_TexCitation]


def _tex_quotes(text: str) -> Iterator[_TexQuote]:
    text = _TEX_COMMENT_RE.sub("", text)
    for block in _TEX_QUOTE_RE.finditer(text):
        body, citations = _tex_text(block.group("body") + block.group("after"))
        before = _TEX_PARAGRAPH_END_RE.split(text[: block.start()].rstrip())[-1]
        # Only a page citation introduces the quotation; others support the prose.
        introduced = [c for c in _tex_text(before)[1] if c.first is not None]
        for quote, offset, own in split_quotations(body, citations):
            start = offset or len(body) - len(body.lstrip())
            line = 1 + text.count("\n", 0, block.start("body"))
            line += body.count("\n", 0, start)
            marked = opens_with_quote_mark(body)
            yield _TexQuote(quote, line, marked, own or introduced)


def _tex_text(tex: str) -> tuple[str, list[_TexCitation]]:
    """Convert LaTeX to plain text with one ``SOURCE_MARK`` for each citation."""
    citations = []

    def cite(match: re.Match[str]) -> str:
        notes = re.findall(r"\[([^\]]*)\]", match.group("notes"))
        note = notes[-1].replace("~", " ").replace("\\", "") if notes else ""
        pdf_page = _TEX_PDF_PAGE_RE.search(note)
        page = pdf_page or _TEX_PAGE_RE.search(note)
        first = int(page["first"]) if page else None
        last = int(page["last"] or page["first"]) if page else None
        keys = [key.strip() for key in match.group("keys").split(",")]
        citations.extend(_TexCitation(k, first, last, bool(pdf_page)) for k in keys)
        return SOURCE_MARK * len(keys)

    text = _TEX_CITE_RE.sub(cite, tex)
    for pattern, replacement in _TEX_TEXT:
        text = pattern.sub(replacement, text)
    return text, citations


def _verify_tex_quote(
    conn, quote: _TexQuote, library: dict[str, list[str]] | None, path: Path
) -> QuoteVerification:
    def failed(detail: str, key: str | None = None, page: int = 0):
        return QuoteVerification(
            "structural-error", page, quote.text, key, None, quote.line, detail
        )

    cited = list(dict.fromkeys(quote.citations))
    if not cited:
        if quote.marked:
            return failed("the quotation has no citation")
        return QuoteVerification("skipped", 0, quote.text, line=quote.line)
    if len(cited) > 1:
        return failed("the quotation has more than one citation")
    if not quote.text.strip():
        return failed("the quotation is empty")
    citation = cited[0]
    if citation.first is None or citation.last is None:
        return failed("the citation gives no page", citation.key)
    if library is None:
        raise ValueError(f"{path}:{quote.line} cites a BibTeX key; pass --bib <file>")
    if citation.key not in library:
        return failed("the key is not in the --bib files", citation.key, citation.first)
    if not library[citation.key]:
        detail = "no PDF in the file field of the key is indexed"
        return failed(detail, citation.key, citation.first)
    results = []
    for source_path in library[citation.key]:
        starts = [citation.first]
        if not citation.pdf_page:
            starts += _pages_printing(conn, source_path, citation.first)
        span = citation.last - citation.first
        for start in starts:
            checked = verify_quote(
                conn, source_path, start, quote.text, max(start, start + span)
            )
            results.append(checked)
            if checked.status in {"exact", "normalised"}:
                break
    # Without a match, report a page that exists rather than one that does not.
    order = ("exact", "normalised", "not-found", "page-not-indexed")
    best = min(results, key=lambda result: order.index(result.status))
    printed = best.physical_page != citation.first
    return replace(
        best,
        citation_key=citation.key,
        line=quote.line,
        detail=f"cited as p. {citation.first}" if printed else "",
    )


def _pages_printing(conn, source_path: str, number: int) -> list[int]:
    """Return the PDF pages of a source that print ``number`` as their page number.

    A printed page number stands on a line of its own, or starts or ends the
    first or last line of the page.
    """
    pages = []
    for page, text in conn.execute(
        "SELECT physical_page, text FROM pages JOIN sources USING (source_pk) "
        "WHERE path = ? ORDER BY physical_page",
        (source_path,),
    ):
        lines = [line.split() for line in text.splitlines() if line.strip()]
        if [str(number)] in lines or any(
            str(number) in (line[0], line[-1]) for line in lines[:1] + lines[-1:]
        ):
            pages.append(page)
    return pages


def _load_library(conn, bib_paths: Sequence[Path]) -> dict[str, list[str]]:
    """Map each BibTeX key to the indexed PDFs named in its ``file`` field.

    A PDF is matched by file name, because a reference manager exports paths
    that differ from the indexed copies.
    """
    indexed = defaultdict(list)
    for (path,) in conn.execute("SELECT path FROM sources WHERE source_type = 'pdf'"):
        indexed[_file_name(path)].append(path)
    library: dict[str, list[str]] = {}
    for bib_path in bib_paths:
        text = Path(bib_path).read_text(encoding="utf-8")
        entries = list(_BIB_ENTRY_RE.finditer(text))
        ends = [entry.start() for entry in entries[1:]] + [len(text)]
        for entry, end in zip(entries, ends, strict=True):
            sources = library.setdefault(entry.group("key"), [])
            for attached in _BIB_FILE_RE.finditer(text, entry.end(), end):
                for name in _PDF_NAME_RE.findall(attached.group("value")):
                    sources.extend(indexed.get(_file_name(name), []))
    return library


def _file_name(path: str) -> str:
    return unicodedata.normalize("NFC", path.rsplit("/", 1)[-1].strip())
