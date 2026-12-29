"""Verify the quotations in Markdown, LaTeX, and Jupytext percent-format files."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .paths import file_sha256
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

_TEX_COMMENT_RE = re.compile(r"((?:^|[^\\])(?:\\\\)*)%.*")
_TEX_QUOTE_RE = re.compile(
    r"\\begin\{(?P<name>quote|quotation)\}(?P<body>.*?)\\end\{(?P=name)\}",
    re.DOTALL,
)
_TEX_CITE_RE = re.compile(
    r"\\[A-Za-z]*cite[A-Za-z]*\*?\s*(?P<notes>(?:\[[^\]]*\]\s*)*)\{(?P<keys>[^}]*)\}"
)
# The text before a quote block ends at a blank line, an item, or another environment.
_TEX_PARAGRAPH_END_RE = re.compile(r"\n[^\S\n]*\n|\\item\b|\\(?:begin|end)\{[^}]*\}")
_TEX_PAGE_RE = re.compile(
    r"\bpp?\.?\s*(?P<first>\d+)(?:\s*[-\u2013]+\s*(?P<last>\d+))?"
)
_TEX_TEXT = [
    (re.compile(pattern), text)
    for pattern, text in (
        (r"\\l?dots\b\s*", "\u2026"),
        (r"\\(?:text)?degree\b(?:\s*\{\s*\}|[^\S\n]*)", "\u00b0"),
        # With empty braces, the command prints a symbol, so it stays and fails.
        (r"\\(?:emph|text[a-z]+)\s*(?=\{(?!\s*\}))", ""),
        (r"\\times(?![A-Za-z])", "\u00d7"),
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
_BIB_FILE_RE = re.compile(
    r"(?:^|,)\s*file\s*=\s*(?:\{(?P<braced>[^}]*)\}|\"(?P<quoted>[^\"]*)\")",
    re.IGNORECASE | re.MULTILINE,
)
# A path alone, or one between the description and the type that Zotero and JabRef add.
# Both put a backslash before a ``;`` or ``:`` that belongs to one of these parts.
_BIB_PDF_RE = re.compile(
    r"(?:(?:(?:\\.|[^:\\]){2,})?:)?"
    r"(?P<path>(?:[A-Za-z]:)?(?:\\.|[^:\\])+\.pdf)(?::[^:]*)?",
    re.IGNORECASE,
)
_BIB_ESCAPE_RE = re.compile(r"\\([^A-Za-z0-9.])")
# An attachment ends with a file extension or a type, such as PDF or application/pdf.
_BIB_ENTRY_END_RE = re.compile(r"(?:\.\w{2,5}|:[\w.+-]+(?:/[\w.+-]+)?)$")

_Library = Callable[[str], tuple[list[str], str]]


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
        if line.startswith(("# %%", "#%%")):
            in_markdown = "[markdown]" in line
            yield number, ""
        elif in_markdown:
            if line.startswith("#"):
                yield number, line[1:].removeprefix(" ")
            elif not line.strip():
                yield number, ""


@dataclass(frozen=True)
class _TexCitation:
    key: str
    first: int | None
    last: int | None


@dataclass(frozen=True)
class _TexQuote:
    text: str
    line: int
    marked: bool
    citations: list[_TexCitation]


def _tex_quotes(text: str) -> Iterator[_TexQuote]:
    text = _TEX_COMMENT_RE.sub(r"\1", text)
    for block in _TEX_QUOTE_RE.finditer(text):
        body, citations, originals = _tex_text(block.group("body"))
        before = _TEX_PARAGRAPH_END_RE.split(text[: block.start()].rstrip())[-1]
        # Only a page citation introduces the quotation; others support the prose.
        introduced = [c for c in _tex_text(before)[1] if c.first is not None]
        for quote, offset, own in split_quotations(body, citations, originals):
            start = offset or len(body) - len(body.lstrip())
            line = 1 + text.count("\n", 0, block.start("body"))
            line += body.count("\n", 0, start)
            marked = opens_with_quote_mark(body)
            yield _TexQuote(quote, line, marked, own or introduced)


def _tex_text(tex: str) -> tuple[str, list[_TexCitation], list[str]]:
    """Convert LaTeX to plain text with one ``SOURCE_MARK`` for each citation."""
    citations: list[_TexCitation] = []
    originals: list[str] = []

    def cite(match: re.Match[str]) -> str:
        notes = re.findall(r"\[([^\]]*)\]", match.group("notes"))
        note = notes[-1].replace("~", " ").replace("\\", "") if notes else ""
        page = _TEX_PAGE_RE.search(note)
        first = int(page["first"]) if page else None
        last = int(page["last"] or page["first"]) if page else None
        keys = [key.strip() for key in match.group("keys").split(",") if key.strip()]
        citations.extend(_TexCitation(key, first, last) for key in keys)
        originals.extend(([match.group(0)] + [""] * len(keys))[: len(keys)])
        return SOURCE_MARK * len(keys)

    text = _TEX_CITE_RE.sub(cite, tex)
    for pattern, replacement in _TEX_TEXT:
        text = pattern.sub(replacement, text)
    return text, citations, originals


def _verify_tex_quote(
    conn, quote: _TexQuote, library: _Library | None, path: Path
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
    sources, problem = library(citation.key)
    if problem:
        return failed(problem, citation.key, citation.first)
    results = []
    for source_path in sources:
        printing = _pages_printing(conn, source_path, citation.first)
        span = citation.last - citation.first
        for start in [citation.first, *printing]:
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

    A page number starts or ends the first or last line of a page. If no page
    prints the number there, one that has it on a line of its own counts, because
    the PDF text can put other lines after the page number.
    """
    at_edge, alone = [], []
    for page, text in conn.execute(
        "SELECT physical_page, text FROM pages JOIN sources USING (source_pk) "
        "WHERE path = ? ORDER BY physical_page",
        (source_path,),
    ):
        lines = [line.split() for line in text.splitlines() if line.strip()]
        if any(str(number) in (line[0], line[-1]) for line in lines[:1] + lines[-1:]):
            at_edge.append(page)
        elif [str(number)] in lines:
            alone.append(page)
    return at_edge or alone


def _bib_pdf_paths(value: str) -> Iterator[Path]:
    """Extract PDF paths from a BibTeX ``file`` field value."""
    entries: list[str] = []
    for chunk in re.split(r"(?<!\\);", value):
        # Rejoin a `;` that occurred inside a filename rather than between attachments.
        if entries and not _BIB_ENTRY_END_RE.search(entries[-1].strip()):
            entries[-1] = f"{entries[-1]};{chunk}"
        else:
            entries.append(chunk)
    for entry in entries:
        if match := _BIB_PDF_RE.fullmatch(entry.strip("{} \t\r\n")):
            path = _BIB_ESCAPE_RE.sub(r"\1", match["path"])
            yield Path(path.replace("\\", "/"))


def _load_library(conn, bib_paths: Sequence[Path]) -> _Library:
    """Return a function that finds the indexed PDFs of a BibTeX key.

    A PDF in the ``file`` field is matched by file name, because a reference
    manager exports paths that differ from the indexed copies. The function
    returns the source paths, or none and the reason.
    """
    indexed = defaultdict(list)
    for path, sha256 in conn.execute(
        "SELECT path, sha256 FROM sources WHERE source_type = 'pdf'"
    ):
        indexed[path.rsplit("/", 1)[-1]].append((path, sha256))
    attached: dict[str, list[Path]] = {}
    for bib_path in bib_paths:
        text = Path(bib_path).read_text(encoding="utf-8")
        entries = list(_BIB_ENTRY_RE.finditer(text))
        ends = [entry.start() for entry in entries[1:]] + [len(text)]
        for entry, end in zip(entries, ends, strict=True):
            files = attached.setdefault(entry.group("key"), [])
            for field_match in _BIB_FILE_RE.finditer(text, entry.end() - 1, end):
                value = field_match.group("braced") or field_match.group("quoted") or ""
                for path in _bib_pdf_paths(value):
                    files.append(Path(bib_path).parent / path)

    def find(key: str) -> tuple[list[str], str]:
        if key not in attached:
            return [], "the key is not in the --bib files"
        sources = []
        for file in attached[key]:
            copies = indexed.get(file.name, [])
            if len({sha256 for _, sha256 in copies}) > 1:
                # Editions of a report can share a file name, so compare the content.
                cited = file_sha256(file) if file.is_file() else None
                same = [copy for copy in copies if copy[1] == cited]
                if not same:
                    names = ", ".join(path for path, _ in copies)
                    return (
                        [],
                        f"different indexed PDFs have the name of {file}: {names}",
                    )
                copies = same
            sources.extend(path for path, _ in copies)
        if not sources:
            return [], "no PDF in the file field of the key is indexed"
        return sources, ""

    return find
