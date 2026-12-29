from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import unquote

from .chunking import normalise_text
from .paths import PathAuthorityError, normalise_source_path, source_row_for_path
from .source_links import load_source_links, parse_source_link_destination

_DEFINITION_LIKE_RE = re.compile(r"^\[(?P<key>[^\]]+)\]:")
_CITATION_RE = re.compile(r"\[[^\]]*\]\[(?P<key>[^\]]+)\]")
# A code span, a reference citation, or an inline link.
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(?:.*?[^`])??\1(?!`)")
_SOURCE_RE = re.compile(
    _CODE_SPAN_RE.pattern
    + "|"
    + _CITATION_RE.pattern
    + r"|\[[^\]]*\]\((?P<destination><[^>]*>|(?:[^()]|\([^()]*\))*)\)"
)
# Replaces each source inside a quote block while its quotation marks are paired.
SOURCE_MARK = "\ufffc"
_PDF_PATH_RE = re.compile(r"\.pdf\b", re.IGNORECASE)
# A list item indents its blockquotes by any depth.
_BLOCKQUOTE_RE = re.compile(r"^\s*>\s?(?P<quote>.*)$")
_QUOTE_EMPHASIS_RE = re.compile(r'(?<!\S)[*_]+(?=["\u201c])|(?<=["\u201d])[*_]+')
_LIST_ITEM_RE = re.compile(r"^\s{0,3}(?:[-+*]|\d+[.)])\s+")
_HEADING_OR_RULE_RE = re.compile(r"^\s{0,3}(?:#{1,6}\s|[-*_](?:\s*[-*_]){2,}\s*$)")
# Stands for a hyphen that ends a line of page text. The text does not say whether
# the hyphen belongs to the word ("load-shedding") or only splits it ("uti-lization").
_BREAK = "\x00"
# The same before a capital, which can also start a sentence in the next column.
_CAPITAL_BREAK = "\x01"
_ANY_BREAK = f"[{_BREAK}{_CAPITAL_BREAK}]"
_HYPHEN = "[-\xad\u2010\u2011]"
_LINE_END_HYPHEN_RE = re.compile(rf"{_HYPHEN}(?<=\w.)[^\S\n]*\n\s*(?=(\w))")
_LINE_END_BEFORE_RE = re.compile(rf"[^\W\d_]{_HYPHEN}[^\S\n]*\n\s*$")
_SOFT_HYPHEN_RE = re.compile(r"\xad(?:[^\S\n]*\n\s*)?")
_WORD_HYPHEN_RE = re.compile(r"((?<=\w)- ?(?=\w))")
_BETWEEN_LETTERS_RE = re.compile(r"(?<=[^\W\d_])(?=[^\W\d_])")
_OMISSION_RE = re.compile(r"\s*(?:\[(?:\.{3}|\u2026)\]|\.{3}|\u2026)\s*")
# A quotation, and each passage beside an omission, holds whole words and numbers,
# including signs, thousands/decimal separators, and line-wrapped words.
_START_EDGE = r"(?!(?<=\w)\w|(?<=\d[.,])\d|(?<=[-\u2212+])\d|(?<=\x00)[^\W\d_])"
_END_EDGE = (
    r"(?!(?<=\w)\w|(?<=\d)[.,]\d"
    rf"|(?<=[^\W\d_])(?:{_ANY_BREAK}|{_HYPHEN}[^\S\n]*\n\s*[^\W\d_]))"
)
_START_EDGE_RE = re.compile(_START_EDGE)
_END_EDGE_RE = re.compile(_END_EDGE)
_FENCE_RE = re.compile(r"^\s{0,3}(?P<marker>`{3,}|~{3,})(?P<suffix>.*)$")
_PLAIN_MARKS = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
    }
)


@dataclass(frozen=True)
class QuoteVerification:
    status: str
    physical_page: int
    quote: str
    citation_key: str | None = None
    source_path: str | None = None
    line: int = 0
    detail: str = ""


def verify_quote(
    conn, source_path: str, first_page: int, quote: str, last_page: int | None = None
) -> QuoteVerification:
    """Verify a quotation against consecutive retained pages read as one text.

    Pages ``first_page`` to ``last_page`` (default ``first_page``) are joined
    in order with a line break, so a quotation that continues across a page
    break matches after normalisation. The result reports the first page, and
    ``page-not-indexed`` when any page in the range is not indexed.

    ``normalised`` ignores differences in whitespace, curly quote marks, hyphen and
    degree characters, case, spaces around a multiplication sign, and hyphens at line ends. A
    marked omission (``...`` or ``[...]``) may stand for any whole words, but the
    passages around it must follow in order.
    """
    last_page = first_page if last_page is None else last_page

    def result(status: str) -> QuoteVerification:
        return QuoteVerification(status, first_page, quote, source_path=source_path)

    if not quote.strip():
        return result("structural-error")
    rows = conn.execute(
        """
        SELECT pages.text FROM pages
        JOIN sources ON sources.source_pk = pages.source_pk
        WHERE sources.path = ? AND pages.physical_page BETWEEN ? AND ?
        ORDER BY pages.physical_page
        """,
        (source_path, first_page, last_page),
    ).fetchall()
    if len(rows) != last_page - first_page + 1:
        return result("page-not-indexed")
    page_text = "\n".join(row["text"] for row in rows)
    if _contains(page_text, quote):
        return result("exact")
    folded_quote = _fold_quote_text(quote)
    folded_page = _fold_quote_text(_mark_line_end_hyphens(page_text))
    if _contains(folded_page, folded_quote):
        return result("normalised")
    # The pattern is slower than the comparison above, which settles most quotations.
    passages = _OMISSION_RE.split(folded_quote)
    omitted = f"{_END_EDGE}.*?{_START_EDGE}"
    pattern = _START_EDGE + omitted.join(map(_passage_pattern, passages)) + _END_EDGE
    if any(passages) and re.search(pattern, folded_page, re.DOTALL):
        return result("normalised")
    return result("not-found")


def _contains(text: str, passage: str) -> bool:
    """Find a passage whose ends do not cut a word, number, or sign of ``text``."""
    start = text.find(passage)
    while start >= 0:
        if (
            _START_EDGE_RE.match(text, start)
            and _END_EDGE_RE.match(text, start + len(passage))
            and not (
                start
                and text[start].islower()
                and _LINE_END_BEFORE_RE.search(text[:start])
            )
        ):
            return True
        start = text.find(passage, start + 1)
    return False


def _mark_line_end_hyphens(text: str) -> str:
    return _LINE_END_HYPHEN_RE.sub(
        lambda match: _CAPITAL_BREAK if match[1].isupper() else _BREAK, text
    )


def _fold_quote_text(text: str) -> str:
    """Collapse whitespace, unify look-alike marks, drop soft hyphens, and fold case."""
    text = normalise_text(_SOFT_HYPHEN_RE.sub("", text))
    # Many PDFs print the ordinal sign where an author types a degree sign.
    text = text.replace("\u00ba", "\u00b0")
    text = text.replace(" \u00d7", "\u00d7").replace("\u00d7 ", "\u00d7")
    return text.translate(_PLAIN_MARKS).casefold()


def _passage_pattern(passage: str) -> str:
    """Match a passage in page text whose line-end hyphens are marked.

    A line-end hyphen matches a hyphen of the passage, or nothing between two
    letters. Between digits it never matches nothing, so 10-20 is not 1020.
    """
    # The capturing split puts each hyphen of the passage at an odd index.
    return "".join(
        f"(?:{re.escape(part)}|{_ANY_BREAK})"
        if index % 2
        else _BETWEEN_LETTERS_RE.sub(f"{_ANY_BREAK}?", re.escape(part))
        for index, part in enumerate(_WORD_HYPHEN_RE.split(passage))
    )


@dataclass
class ReferenceDefinition:
    key: str
    page: int
    path: str


@dataclass
class CitationIssue:
    key: str
    kind: str
    detail: str
    line: int = 0


@dataclass
class ReportVerification:
    definitions: dict[str, ReferenceDefinition] = field(default_factory=dict)
    citation_keys_used: set[str] = field(default_factory=set)
    citation_issues: list[CitationIssue] = field(default_factory=list)
    quote_results: list[QuoteVerification] = field(default_factory=list)
    source_link_issues: list[str] = field(default_factory=list)
    source_rows: dict[str, sqlite3.Row] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            not self.citation_issues
            and not self.source_link_issues
            and all(q.status in {"exact", "normalised"} for q in self.quote_results)
        )


def _parse_definitions(
    lines: list[tuple[int, str]],
) -> tuple[dict[str, ReferenceDefinition], list[CitationIssue], dict[str, _Source]]:
    """Return the usable definitions, an issue for each other one, and every source."""
    out: dict[str, ReferenceDefinition] = {}
    issues: list[CitationIssue] = []
    sources: dict[str, _Source] = {}
    for number, line in lines:
        like = _DEFINITION_LIKE_RE.match(line)
        if not like:
            continue
        key = like.group("key")
        destination = line[like.end() :].strip()
        sources.setdefault(key, _source_at(destination, key))
        parsed = parse_source_link_destination(destination)
        if parsed is None:
            kind = "malformed-page"
            detail = "reference definition must end with #page=<positive integer>"
        elif existing := out.get(key):
            kind = (
                "duplicate-definition"
                if (existing.path, existing.page) == parsed
                else "ambiguous-definition"
            )
            detail = "duplicate reference definition label"
        else:
            path, page = parsed
            out[key] = ReferenceDefinition(key, page, path)
            continue
        issues.append(CitationIssue(key, kind, detail, number))
    return out, issues, sources


def is_remote(path: str) -> bool:
    return "://" in path


def _resolve_page(
    conn, path: str, page: int, base: Path, root: Path
) -> tuple[sqlite3.Row | None, str, str]:
    """Return the source row of a cited page, or None with an issue kind and detail.

    The row is also returned for a page that is not indexed.
    """
    if page <= 0:
        return None, "bad-page", "page must be positive"
    # Markdown destinations are usually percent-encoded, but a file name may hold a %.
    for candidate in (path, unquote(path)):
        try:
            source_path = normalise_source_path(root, candidate, base=base)
        except PathAuthorityError as exc:
            return None, "path-outside-root", str(exc)
        if source_row := source_row_for_path(conn, source_path):
            break
    else:
        return None, "unindexed-path", f"{path} is not indexed"
    page_row = conn.execute(
        "SELECT physical_page FROM pages WHERE source_pk = ? AND physical_page = ?",
        (source_row["source_pk"], page),
    ).fetchone()
    if page_row is None:
        detail = f"page {page} is not indexed for {source_row['path']}"
        return source_row, "page-not-indexed", detail
    return source_row, "", ""


@dataclass(frozen=True)
class _Source:
    """A source stated for a quotation.

    ``page`` is None for a source that is not a local PDF page, and 0 for a local
    PDF linked without a page or a label without a reference definition.
    """

    key: str | None = None
    path: str = ""
    page: int | None = None


def _source_at(destination: str, key: str | None = None) -> _Source:
    path, page = parse_source_link_destination(destination) or (destination, None)
    if page is None and _PDF_PATH_RE.search(path):
        page = 0
    return _Source(key, path, None if is_remote(path) else page)


def split_quotations(
    text: str, sources: list, originals: list[str] | None = None
) -> list[tuple[str, int, list]]:
    """Split a quote block into quotations, their offsets, and their own sources.

    ``text`` holds one ``SOURCE_MARK`` for each item of ``sources``. A block that
    opens with a quotation mark holds one quotation for each outermost pair of
    marks, and each belongs to the sources stated next after it. Any other block,
    or one whose marks do not pair up, is a single quotation. If ``originals`` is
    given, any ``SOURCE_MARK`` inside a returned quotation is restored to its
    original text so the sentinel never appears in output.
    """

    def restore(fragment: str, offset: int) -> str:
        if not originals or SOURCE_MARK not in fragment:
            return fragment
        items = iter(originals[text.count(SOURCE_MARK, 0, offset) :])
        return re.sub(SOURCE_MARK, lambda _: next(items), fragment)

    spans: list[tuple[int, int]] = []
    depth = start = 0
    for match in re.finditer(r'["\u201c\u201d]', text):
        index = match.start()
        before, after = text[max(index - 1, 0) : index], text[index + 1 : index + 2]
        opens = match.group() == "\u201c" or (
            match.group() == '"'
            and (not before or before in " \n\t([\u2018'\u2014\u2013-")
            and bool(after.strip())
        )
        if opens:
            start = start if depth else index + 1
            depth += 1
        elif depth:
            depth -= 1
            if not depth:
                spans.append((start, index))
        else:
            spans = []
            break
    if depth or not spans or text[: spans[0][0] - 1].strip():
        quote = re.sub(
            rf"\s*[(\[]?{SOURCE_MARK}(?:\s*(?:,|and)\s*{SOURCE_MARK})*[)\]]?\W*$",
            "",
            text,
        ).strip()
        quote = restore(quote, 0)
        return [(quote.removeprefix('"').removesuffix('"'), 0, sources)]
    # The sources stated between each quotation and the next one.
    groups = []
    for index, (_, end) in enumerate(spans):
        gap_end = spans[index + 1][0] if index + 1 < len(spans) else len(text)
        first = text.count(SOURCE_MARK, 0, end)
        groups.append(sources[first : first + text.count(SOURCE_MARK, end, gap_end)])
    return [
        (
            restore(text[start:end], start),
            start,
            next(filter(None, groups[index:]), []),
        )
        for index, (start, end) in enumerate(spans)
    ]


def opens_with_quote_mark(text: str) -> bool:
    return text.lstrip()[:1] in {'"', "\u201c"}


def _sources_in(
    text: str, defined: dict[str, _Source]
) -> tuple[list[_Source], list[str]]:
    sources, originals = [], []
    for match in _SOURCE_RE.finditer(text):
        originals.append(match.group(0))
        if key := match.group("key"):
            sources.append(defined.get(key, _Source(key, page=0)))
        else:
            sources.append(_source_at(match.group("destination") or ""))
    return sources, originals


def verify_markdown(
    conn, lines: Iterable[tuple[int, str]], base: Path, root: Path
) -> ReportVerification:
    """Verify the citations and blockquotes in numbered lines of Markdown.

    A quotation must occur on every page cited after it in its own blockquote. If
    there is none, it takes the only page cited in the paragraph or list item
    before the blockquote. A block that is neither cited nor in quotation marks,
    or that states another kind of source, gets the status ``skipped``.
    """
    prose = _prose_lines(lines)
    # A mark stays where code was, so that the text around it does not form a label.
    without_code = [(number, _CODE_SPAN_RE.sub("``", line)) for number, line in prose]
    definitions, parse_issues, defined = _parse_definitions(without_code)
    result = ReportVerification(definitions=definitions)
    result.citation_issues.extend(parse_issues)
    first_use: dict[str, int] = {}
    for number, line in without_code:
        for match in _CITATION_RE.finditer(line):
            first_use.setdefault(match.group("key"), number)
    result.citation_keys_used = set(first_use)
    problems = {issue.key: issue.detail for issue in parse_issues}
    for key in sorted(first_use.keys() - problems.keys()):
        if definition := definitions.get(key):
            row, kind, detail = _resolve_page(
                conn, definition.path, definition.page, base, root
            )
        else:
            row, kind = None, "missing-definition"
            detail = "no reference definition found"
        if row is not None:
            result.source_rows[key] = row
        if kind:
            result.citation_issues.append(
                CitationIssue(key, kind, detail, first_use[key])
            )
            problems[key] = detail

    def check(
        quote: str, line: int, marked: bool, own: list[_Source], before: list[_Source]
    ) -> QuoteVerification:
        def failed(detail: str, key: str | None = None) -> QuoteVerification:
            return QuoteVerification(
                "structural-error", 0, quote, key, line=line, detail=detail
            )

        sources = own or before
        cited = list(dict.fromkeys(s for s in sources if s.page is not None))
        if not marked:
            # Prose such as m[i][j] looks like a citation with an undefined label.
            cited = [source for source in cited if source.page]
        elif not own:
            # A page link introduces the quotation; a link to the whole PDF does not.
            cited = [source for source in cited if source.page] or cited
        if not cited:
            if sources or not marked:
                return QuoteVerification("skipped", 0, quote, line=line)
            return failed("the quotation cites no PDF page")
        if not quote.strip():
            return failed("the quotation is empty")
        if not own and len(cited) > 1:
            return failed("the text before the quotation cites more than one page")
        results, broken = [], []
        for source in cited:
            if source.key is not None:
                row = result.source_rows.get(source.key)
                problem = problems.get(source.key, "")
            else:
                row, _, problem = _resolve_page(
                    conn, source.path, source.page or 0, base, root
                )
                if not source.page:
                    problem = f"the link to {source.path} gives no #page=<number>"
            if row is None or problem:
                label = f"[{source.key}] " if source.key else ""
                broken.append(failed(label + problem, source.key))
            else:
                checked = verify_quote(conn, row["path"], source.page or 0, quote)
                results.append(replace(checked, citation_key=source.key, line=line))
        if broken:
            return broken[0]
        unverified = [r for r in results if r.status not in {"exact", "normalised"}]
        return (unverified or results)[0]

    paragraph: list[_Source] = []
    paragraph_break_pending = False
    index = 0
    while index < len(prose):
        _, line = prose[index]
        if _BLOCKQUOTE_RE.match(line):
            first = index
            parts = []
            while index < len(prose) and (
                match := _BLOCKQUOTE_RE.match(prose[index][1])
            ):
                parts.append(match.group("quote"))
                index += 1
            text = _QUOTE_EMPHASIS_RE.sub("", "\n".join(parts).strip())
            sources, originals = _sources_in(text, defined)
            text = _SOURCE_RE.sub(SOURCE_MARK, text)
            for quote, offset, own in split_quotations(text, sources, originals):
                number = prose[first + text.count("\n", 0, offset)][0]
                marked = opens_with_quote_mark(text)
                result.quote_results.append(
                    check(quote, number, marked, own, paragraph)
                )
            paragraph_break_pending = True
            continue
        index += 1
        if line.strip() == "":
            paragraph_break_pending = True
            continue
        cited = [s for s in _sources_in(line, defined)[0] if s.page is not None]
        if _HEADING_OR_RULE_RE.match(line):
            paragraph = []
        elif paragraph_break_pending or _LIST_ITEM_RE.match(line):
            paragraph = cited
        else:
            paragraph = paragraph + cited
        paragraph_break_pending = False
    return result


def verify_report(
    conn,
    report_path: Path,
    root: Path,
    *,
    source_links_path: Path | None = None,
    source_links_root: Path | None = None,
) -> ReportVerification:
    report_path = Path(report_path)
    root = Path(root).resolve()
    lines = enumerate(report_path.read_text(encoding="utf-8").splitlines(), start=1)
    result = verify_markdown(conn, lines, report_path.resolve().parent, root)
    # Every blockquote of an evidence report must be a verified quotation.
    result.quote_results = [
        replace(quote, status="structural-error")
        if quote.status == "skipped"
        else quote
        for quote in result.quote_results
    ]
    if source_links_path is not None:
        registry_root = Path(source_links_root or root).resolve()
        registry, registry_issues = load_source_links(source_links_path, registry_root)
        result.source_link_issues.extend(registry_issues)
        for source_row in result.source_rows.values():
            source_abs = (root / source_row["path"]).resolve()
            entries = registry.get(source_abs, [])
            if not entries:
                result.source_link_issues.append(
                    f"no source-link entry for {source_row['path']} in {source_links_path}"
                )
            elif len(entries) > 1:
                result.source_link_issues.append(
                    f"{source_row['path']} has {len(entries)} ambiguous entries in {source_links_path}"
                )
            else:
                entry_abs = (registry_root / entries[0].local_path).resolve()
                if entry_abs != source_abs:
                    result.source_link_issues.append(
                        f"{entries[0].local_path} in {source_links_path} does not agree with the database"
                    )
    return result


def _prose_lines(lines: Iterable[tuple[int, str]]) -> list[tuple[int, str]]:
    """Remove non-prose regions before citation and quote scanning."""
    output: list[tuple[int, str]] = []
    fenced = False
    fence_marker = ""
    fence_length = 0
    in_comment = False
    for number, raw in lines:
        line = raw
        fence = _FENCE_RE.match(line)
        if fenced:
            if (
                fence
                and fence.group("marker")[0] == fence_marker
                and len(fence.group("marker")) >= fence_length
                and not fence.group("suffix").strip()
            ):
                fenced = False
            continue
        if fence:
            fenced = True
            fence_marker = fence.group("marker")[0]
            fence_length = len(fence.group("marker"))
            continue
        if line.startswith(("    ", "\t")) and not _BLOCKQUOTE_RE.match(line):
            continue
        while in_comment or "<!--" in line:
            if in_comment:
                end = line.find("-->")
                if end < 0:
                    line = ""
                    break
                line = line[end + 3 :]
                in_comment = False
            else:
                # Code can name the mark without opening a comment.
                start = _CODE_SPAN_RE.sub(lambda m: " " * len(m[0]), line).find("<!--")
                if start < 0:
                    break
                end = line.find("-->", start + 4)
                if end < 0:
                    line = line[:start]
                    in_comment = True
                    break
                line = line[:start] + line[end + 3 :]
        output.append((number, line))
    return output
