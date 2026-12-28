from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
from pathlib import Path

from .chunking import normalise_text
from .paths import PathAuthorityError, normalise_source_path, source_row_for_path
from .source_links import load_source_links, parse_source_link_destination

_DEFINITION_LIKE_RE = re.compile(r"^\[(?P<key>[^\]]+)\]:")
_CITATION_RE = re.compile(r"\[[^\]]*\]\[(?P<key>[^\]]+)\]")
_BLOCKQUOTE_RE = re.compile(r"^>\s?(?P<quote>.*)$")
# Stands for a hyphen that ends a line of page text. The text does not say whether
# the hyphen belongs to the word ("load-shedding") or only splits it ("uti-lization").
_BREAK = "\x00"
_LINE_END_HYPHEN_RE = re.compile(r"(?<=\w)[-\xad][^\S\n]*\n\s*(?=\w)")
_SOFT_HYPHEN_RE = re.compile(r"\xad(?:[^\S\n]*\n\s*)?")
_WORD_HYPHEN_RE = re.compile(r"((?<=\w)- ?(?=\w))")
_BETWEEN_LETTERS_RE = re.compile(r"(?<=[^\W\d_])(?=[^\W\d_])")
_OMISSION_RE = re.compile(r"\s*(?:\[(?:\.{3}|\u2026)\]|\.{3,4}|\u2026)\s*")
_FENCE_RE = re.compile(r"^\s{0,3}(?P<marker>`{3,}|~{3,})(?P<suffix>.*)$")
# A run of N backticks opens a code span that the next run of exactly N closes.
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)(?:.*?[^`])??\1(?!`)")
_STRAIGHT_QUOTES = str.maketrans(
    {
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


def verify_quote(
    conn, source_path: str, first_page: int, quote: str, last_page: int | None = None
) -> QuoteVerification:
    """Verify a quotation against consecutive retained pages read as one text.

    Pages ``first_page`` to ``last_page`` (default ``first_page``) are joined
    in order with a line break, so a quotation that continues across a page
    break matches after normalisation. The result reports the first page, and
    ``page-not-indexed`` when any page in the range is not indexed.

    ``normalised`` ignores differences in whitespace, curly quote marks, case,
    and hyphens at line ends. A marked omission (``...`` or ``[...]``) may
    stand for any text, but the passages around it must follow in order.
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
    if quote in page_text:
        return result("exact")
    passages = [part for part in _OMISSION_RE.split(_fold_quote_text(quote)) if part]
    pattern = ".*?".join(map(_passage_pattern, passages))
    folded_page = _fold_quote_text(_LINE_END_HYPHEN_RE.sub(_BREAK, page_text))
    if passages and re.search(pattern, folded_page, re.DOTALL):
        return result("normalised")
    return result("not-found")


def _fold_quote_text(text: str) -> str:
    """Collapse whitespace, straighten curly quote marks, drop soft hyphens, fold case."""
    text = normalise_text(_SOFT_HYPHEN_RE.sub("", text))
    return text.translate(_STRAIGHT_QUOTES).casefold()


def _passage_pattern(passage: str) -> str:
    """Match a passage in page text whose line-end hyphens are ``_BREAK``.

    A line-end hyphen matches a hyphen of the passage, or nothing between two
    letters. Between digits it never matches nothing, so 10-20 is not 1020.
    """
    # The capturing split puts each hyphen of the passage at an odd index.
    return "".join(
        f"(?:{re.escape(part)}|{_BREAK})"
        if index % 2
        else _BETWEEN_LETTERS_RE.sub(f"{_BREAK}?", re.escape(part))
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


@dataclass
class ReportVerification:
    definitions: dict[str, ReferenceDefinition] = field(default_factory=dict)
    citation_keys_used: set[str] = field(default_factory=set)
    citation_issues: list[CitationIssue] = field(default_factory=list)
    quote_results: list[QuoteVerification] = field(default_factory=list)
    source_link_issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (
            not self.citation_issues
            and not self.source_link_issues
            and all(q.status in {"exact", "normalised"} for q in self.quote_results)
        )


def _parse_definitions(
    lines: list[str],
) -> tuple[dict[str, ReferenceDefinition], list[CitationIssue], set[str]]:
    out: dict[str, ReferenceDefinition] = {}
    issues: list[CitationIssue] = []
    invalid_keys: set[str] = set()
    for line in lines:
        like = _DEFINITION_LIKE_RE.match(line)
        if not like:
            continue
        key = like.group("key")
        parsed = parse_source_link_destination(line[like.end() :].strip())
        if parsed is None:
            issues.append(
                CitationIssue(
                    key,
                    "malformed-page",
                    "reference definition must end with #page=<positive integer>",
                )
            )
            invalid_keys.add(key)
            continue
        path, page = parsed
        existing = out.get(key)
        if existing is not None:
            kind = (
                "duplicate-definition"
                if (existing.path, existing.page) == (path, page)
                else "ambiguous-definition"
            )
            issues.append(
                CitationIssue(key, kind, "duplicate reference definition label")
            )
            invalid_keys.add(key)
            continue
        out[key] = ReferenceDefinition(key, page, path)
    return out, issues, invalid_keys


def _row_for_definition(conn, defn: ReferenceDefinition, report_path: Path, root: Path):
    source_path = normalise_source_path(
        root, defn.path, base=report_path.resolve().parent
    )
    return source_row_for_path(conn, source_path)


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
    lines = _prose_lines(report_path.read_text(encoding="utf-8").splitlines())
    definitions, parse_issues, invalid_definition_keys = _parse_definitions(lines)
    result = ReportVerification(definitions=definitions)
    result.citation_issues.extend(parse_issues)
    for line in lines:
        for match in _CITATION_RE.finditer(line):
            result.citation_keys_used.add(match.group("key"))
    # Citations whose source and page resolve, and their source rows.
    viable: dict[str, tuple[sqlite3.Row, ReferenceDefinition]] = {}
    source_rows: dict[str, sqlite3.Row] = {}
    for key in sorted(result.citation_keys_used):
        definition = result.definitions.get(key)
        if key in invalid_definition_keys:
            continue
        if definition is None:
            result.citation_issues.append(
                CitationIssue(
                    key, "missing-definition", "no reference definition found"
                )
            )
            continue
        if definition.page <= 0:
            result.citation_issues.append(
                CitationIssue(key, "bad-page", "page must be positive")
            )
            continue
        try:
            source_row = _row_for_definition(conn, definition, report_path, root)
        except PathAuthorityError as exc:
            result.citation_issues.append(
                CitationIssue(key, "path-outside-root", str(exc))
            )
            continue
        if source_row is None:
            result.citation_issues.append(
                CitationIssue(
                    key, "unindexed-path", f"{definition.path} is not indexed"
                )
            )
            continue
        source_rows[key] = source_row
        page_row = conn.execute(
            "SELECT physical_page FROM pages WHERE source_pk = ? AND physical_page = ?",
            (source_row["source_pk"], definition.page),
        ).fetchone()
        if page_row is None:
            result.citation_issues.append(
                CitationIssue(
                    key,
                    "page-not-indexed",
                    f"page {definition.page} is not indexed for {source_row['path']}",
                )
            )
            continue
        viable[key] = (source_row, definition)
    paragraph_keys: list[str] = []
    paragraph_break_pending = False
    index = 0
    while index < len(lines):
        line = lines[index]
        quote_match = _BLOCKQUOTE_RE.match(line)
        if quote_match:
            quote_parts = [quote_match.group("quote")]
            while index + 1 < len(lines) and (
                next_match := _BLOCKQUOTE_RE.match(lines[index + 1])
            ):
                index += 1
                quote_parts.append(next_match.group("quote"))
            quote_parts[0] = quote_parts[0].lstrip()
            quote_parts[-1] = quote_parts[-1].rstrip()
            quote_parts[0] = quote_parts[0].removeprefix('"')
            quote_parts[-1] = quote_parts[-1].removesuffix('"')
            quote = "\n".join(quote_parts)
            keys = [key for key in dict.fromkeys(paragraph_keys) if key in viable]
            if not quote.strip() or len(keys) != 1:
                result.quote_results.append(
                    QuoteVerification("structural-error", 0, quote)
                )
            else:
                source_row, definition = viable[keys[0]]
                checked = verify_quote(conn, source_row["path"], definition.page, quote)
                result.quote_results.append(replace(checked, citation_key=keys[0]))
            index += 1
            continue
        if line.strip() == "":
            paragraph_break_pending = True
            index += 1
            continue
        citations = [m.group("key") for m in _CITATION_RE.finditer(line)]
        if re.match(
            r"^\s{0,3}(?:#{1,6}\s|[-*_](?:\s*[-*_]){2,}\s*$|(?:[-+*]|\d+[.)])\s+)", line
        ):
            paragraph_keys = []
        elif paragraph_break_pending:
            paragraph_keys = citations
        else:
            paragraph_keys.extend(citations)
        paragraph_break_pending = False
        index += 1
    if source_links_path is not None:
        registry_root = Path(source_links_root or root).resolve()
        registry, registry_issues = load_source_links(source_links_path, registry_root)
        result.source_link_issues.extend(registry_issues)
        for source_row in source_rows.values():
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


def _prose_lines(lines: list[str]) -> list[str]:
    """Remove non-prose regions before citation and quote scanning."""
    output: list[str] = []
    fenced = False
    fence_marker = ""
    fence_length = 0
    in_comment = False
    for raw in lines:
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
        if line.startswith(("    ", "\t")):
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
                start = line.find("<!--")
                end = line.find("-->", start + 4)
                if end < 0:
                    line = line[:start]
                    in_comment = True
                    break
                line = line[:start] + line[end + 3 :]
        output.append(_CODE_SPAN_RE.sub("", line))
    return output
