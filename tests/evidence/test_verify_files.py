"""Verification of quotations in Markdown, LaTeX, and Jupytext files."""

from __future__ import annotations

import json
import sys
from contextlib import closing
from pathlib import Path

import pytest
from conftest import insert_source

from tracecite.cli import main
from tracecite.evidence import schema
from tracecite.evidence.paths import file_sha256

# Page 3 prints the page number 1, as after two pages of front matter.
REPORT = [
    "Contents",
    "Foreword",
    "Annual review 1\nStorage shifts energy from noon to evening at 2 \u00d7 3 = 6\u00b0C.\nLosses are small.",
    # A chart prints 1 on a line of its own, and a credit follows the page number 7.
    "Annual review 2\n1\nStorage also provides reserve.\n7\nPhoto credits",
]
UPDATE = ["Storage shifts energy from noon to evening."]
SEMICOLON = ["Semi;colon file text."]


@pytest.fixture
def workspace(tmp_path, monkeypatch) -> Path:
    """Index test PDFs and run from the root that holds them."""
    monkeypatch.chdir(tmp_path)
    with closing(schema.connect(tmp_path / "evidence.sqlite")) as conn, conn:
        schema.ensure_schema(conn)
        for path, pages in (
            ("pdf/Annual Report.pdf", REPORT),
            ("pdf/update.pdf", UPDATE),
            ("pdf/Part A; Part B.pdf", SEMICOLON),
        ):
            source_pk = insert_source(conn, path)
            conn.executemany(
                "INSERT INTO pages (source_pk, physical_page, text, "
                "extraction_method, extraction_status) VALUES (?, ?, ?, 'text', 'ok')",
                [(source_pk, number, text) for number, text in enumerate(pages, 1)],
            )
    return tmp_path


def run(capsys, *args: str) -> tuple[int, str]:
    code = main(["verify", "files", "--database", "evidence.sqlite", *args])
    return code, capsys.readouterr().out


def check(capsys, *args: str) -> list[tuple[int, str, int]]:
    """Return the line, status, and PDF page of every quotation."""
    _, out = run(capsys, "--json", *args)
    quotes = json.loads(out)["quotes"]
    assert all("\ufffc" not in q["quote"] for q in quotes)
    return [(q["line"], q["status"], q["page"]) for q in quotes]


QUOTE = '"Storage shifts energy from noon to evening"'
PAGE_3 = "[p. 3](pdf/Annual%20Report.pdf#page=3)"
PAGE_4 = "[p. 4](pdf/Annual%20Report.pdf#page=4)"
UPDATE_1 = "[p. 1](pdf/update.pdf#page=1)"
DEFINITION = "[r]: pdf/Annual%20Report.pdf#page=3\n"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # A list item introduces its own quotation, which may be indented.
        (
            f"- Update ({UPDATE_1}).\n- Review ({PAGE_3}):\n\n  > {QUOTE}\n",
            [(4, "exact", 3)],
        ),
        (f"1. Review:\n   - Noon ({PAGE_3}):\n     > *{QUOTE}*\n", [(3, "exact", 3)]),
        (f"Review ([p. 1][r]):\n\n> {QUOTE}\n\n{DEFINITION}", [(3, "exact", 3)]),
        (f"> {QUOTE} ({PAGE_3})\n", [(1, "exact", 3)]),
        # Each quotation of a block belongs to the page cited next after it.
        (
            f'> {QUOTE} ({PAGE_3}), and\n> "Storage also provides reserve." ({PAGE_4}).\n',
            [(1, "exact", 3), (2, "exact", 4)],
        ),
        (f'> "Storage", and "Losses" ({PAGE_3})\n', [(1, "exact", 3)] * 2),
        # A quotation attributed to two pages must occur on both.
        (
            f"> {QUOTE} ({PAGE_3} and {UPDATE_1})\n",
            [(1, "exact", 3)],
        ),
        (
            f"> Storage shifts energy from noon to evening ({PAGE_3} and {UPDATE_1})\n",
            [(1, "exact", 3)],
        ),
        (
            f'> "Losses are small." ({PAGE_3} and {UPDATE_1})\n',
            [(1, "not-found", 1)],
        ),
        # Only a page link before a quotation names its page.
        (
            f"With m[i][j], the [report](pdf/update.pdf) ({PAGE_3}) says:\n\n> {QUOTE}\n",
            [(3, "exact", 3)],
        ),
        # Two page links before a quotation are ambiguous even when one is broken.
        (
            f"See {PAGE_3} and [p. 9](pdf/missing.pdf#page=9):\n\n> {QUOTE}\n",
            [(3, "structural-error", 0)],
        ),
        (f"> {QUOTE}\n", [(1, "structural-error", 0)]),
        # Code or a link among the quoted words is part of the quotation.
        (f'> "Storage `never` shifts energy" ({PAGE_3})\n', [(1, "not-found", 3)]),
        (f"> Storage `never` shifts energy ({PAGE_3})\n", [(1, "not-found", 3)]),
        # A link to a PDF without a page cannot pass unseen.
        (f"> {QUOTE} ([p. 3](pdf/update.pdf))\n", [(1, "structural-error", 0)]),
        (
            f"> {QUOTE} ([p. 3][r])\n\n[r]: pdf/update.pdf#pg=3\n",
            [(1, "structural-error", 0)],
        ),
        ("> **Note:** see `fn()` and [it](pdf/update.pdf).\n", [(1, "skipped", 0)]),
        # Neither a source of another kind nor a callout can be checked.
        (f"> {QUOTE} ([`Sheet!B3`](sheet.md))\n", [(1, "skipped", 0)]),
        (f"> {QUOTE} (`Sheet!B3`)\n", [(1, "skipped", 0)]),
        (f"> {QUOTE} ([p. 3](https://x.org/a.pdf#page=3))\n", [(1, "skipped", 0)]),
        # An ordinary link in the text before does not excuse a missing citation.
        (f"See [site](https://x.org):\n\n> {QUOTE}\n", [(3, "structural-error", 0)]),
        ("See m[i][j].\n\n> **Note:** a callout.\n", [(3, "skipped", 0)]),
    ],
)
def test_markdown_quotations_bind_to_their_own_source(
    body, expected, workspace, capsys
):
    (workspace / "note.md").write_text(body, encoding="utf-8")
    assert check(capsys, "note.md") == expected


def test_jupytext_checks_only_markdown_cells(workspace, capsys):
    (workspace / "page.py").write_text(
        f"# %%\n# > {QUOTE}\ntext = '''\n> {QUOTE}\n'''\n"
        f"# %% [markdown]\n# Review ({PAGE_3}):\n#\n# > {QUOTE}\n"
        f"#%% [markdown]\n# Note ({PAGE_3}):\n\n# Unrelated.\n#\n# > {QUOTE}\n"
        f"# %%\n# > {QUOTE}\n",
        encoding="utf-8",
    )
    assert check(capsys, "page.py") == [(9, "exact", 3), (15, "structural-error", 0)]


BIB = """
@techreport{review_2024,
  title = {Annual Review},
  file = {/home/someone/storage/AB12/notes.html;/home/someone/storage/CD34/Annual Report.pdf}
}
@misc{unindexed_2024,
  file = {update.pdf:files/12/other.pdf:application/pdf}
}
@misc{zotero_2024,
  file = {Snapshot:/home/someone/a.html:text/html;arXiv\\:1706 PDF:/home/someone/update.pdf:application/pdf}
}
@misc{jabref_2024,
  file = {:/home/someone/update.pdf:PDF}
}
@misc{braces_2024,
  file = {{update.pdf}}
}
@misc{zotero_semicolon_2024,
  file = {Full Text PDF:files/12/Part A\\; Part B.pdf:application/pdf;Snapshot:files/13/page:text/html}
}
@misc{semicolon_2024,
  File = {
    C:\\library\\Part A; Part B.pdf
  }
}
"""
TEX_QUOTE = "``Storage shifts energy from noon to evening''"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # A page is the printed number or the PDF page.
        (rf"{TEX_QUOTE} \cite[p.~1]{{review_2024}}", ("exact", 3)),
        (rf"{TEX_QUOTE} \citep[see][pp.~2--3]{{review_2024}}", ("exact", 2)),
        (rf"{TEX_QUOTE} \cite[p.~3]{{review_2024}}", ("exact", 3)),
        (r"``Storage also provides'' \cite[p.~1]{review_2024}", ("not-found", 1)),
        (r"``Storage also provides'' \cite[p.~7]{review_2024}", ("exact", 4)),
        (rf"{TEX_QUOTE} \cite[p.~2, Fig.~3]{{review_2024}}", ("not-found", 2)),
        (
            r"``\emph{Storage} shifts~energy'' \\% \cite[p.~2]{review_2024}" + "\n"
            r"\cite[p.~1]{review_2024}",
            ("exact", 3),
        ),
        (
            r"``2 \times 3 = 6\textdegree{}C'' \cite[p.~1]{review_2024}",
            ("exact", 3),
        ),
        # A command that prints a symbol is not deleted.
        (r"``\textless{}energy from noon'' \cite[p.~1]{review_2024}", ("not-found", 1)),
        # TeX ignores the spaces of a formula.
        (r"``$2\times 3$ ='' \cite[p.~1]{review_2024}", ("normalised", 3)),
        (r"``$2\times3$ ='' \cite[p.~1]{review_2024}", ("normalised", 3)),
        (rf"{TEX_QUOTE} \cite[p.~1]{{zotero_2024}}", ("exact", 1)),
        (rf"{TEX_QUOTE} \cite[p.~1]{{jabref_2024}}", ("exact", 1)),
        (rf"{TEX_QUOTE} \cite[p.~1]{{braces_2024}}", ("exact", 1)),
        (
            r"``Semi;colon file text.'' \cite[p.~1]{semicolon_2024}",
            ("exact", 1),
        ),
        (
            r"``Semi;colon file text.'' \cite[p.~1]{zotero_semicolon_2024}",
            ("exact", 1),
        ),
        (
            r"``Storage \ldots{} noon~[\dots] evening'' \cite[p.~1]{review_2024}",
            ("normalised", 3),
        ),
        (rf"{TEX_QUOTE} \cite{{review_2024}}", ("structural-error", 0)),
        (rf"{TEX_QUOTE} \cite[p.~1]{{missing}}", ("structural-error", 1)),
        (rf"{TEX_QUOTE} \cite[p.~1]{{unindexed_2024}}", ("structural-error", 1)),
        (rf"{TEX_QUOTE} \cite[p.~1]{{review_2024,missing}}", ("structural-error", 0)),
        (TEX_QUOTE, ("structural-error", 0)),
        (r"\emph{The author's own definition.}", ("skipped", 0)),
    ],
)
def test_latex_quotations_resolve_through_bibtex(body, expected, workspace, capsys):
    (workspace / "refs.bib").write_text(BIB, encoding="utf-8")
    (workspace / "paper.tex").write_text(
        "Storage is useful~\\cite{other}.\n\n"
        f"\\begin{{quote}}\n{body}\n\\end{{quote}}\n",
        encoding="utf-8",
    )
    assert check(capsys, "paper.tex", "--bib", "refs.bib") == [(4, *expected)]


def test_latex_tells_editions_with_the_same_file_name_apart(workspace, capsys):
    library = workspace / "library"
    library.mkdir()
    with closing(schema.connect(workspace / "evidence.sqlite")) as conn, conn:
        for year in ("2024", "2026"):
            file = library / year / "plan.pdf"
            file.parent.mkdir()
            file.write_text(year)
            source_pk = insert_source(
                conn, f"pdf/{year}/plan.pdf", sha256=file_sha256(file)
            )
            conn.execute(
                "INSERT INTO pages (source_pk, physical_page, text, "
                "extraction_method, extraction_status) VALUES (?, 1, ?, 'text', 'ok')",
                (source_pk, f"The {year} plan."),
            )
    (library / "refs.bib").write_text(
        "@report{plan_2024,\n  file = {2024/plan.pdf}\n}\n", encoding="utf-8"
    )
    (workspace / "paper.tex").write_text(
        "\\begin{quote}``The 2024 plan'' \\cite[p.~1]{plan_2024}\\end{quote}\n"
        "\\begin{quote}``The 2026 plan'' \\cite[p.~1]{plan_2024}\\end{quote}\n",
        encoding="utf-8",
    )
    args = ("paper.tex", "--bib", "library/refs.bib")
    assert check(capsys, *args) == [(1, "exact", 1), (2, "not-found", 1)]

    (library / "2024/plan.pdf").unlink()
    assert check(capsys, *args) == [(n, "structural-error", 1) for n in (1, 2)]


def test_latex_citation_before_the_block_binds(workspace, capsys):
    (workspace / "refs.bib").write_text(BIB, encoding="utf-8")
    (workspace / "paper.tex").write_text(
        "\\begin{itemize}\n"
        "\\item Background~\\cite[p.~2]{review_2024}.\n"
        "\\item \\citet[p.~1]{review_2024} states:\n"
        f"\\begin{{quotation}}\n{TEX_QUOTE}\n\\end{{quotation}}\n"
        "\\end{itemize}\n",
        encoding="utf-8",
    )
    quotes = check(capsys, "paper.tex", "--bib", "refs.bib")
    assert quotes == [(5, "exact", 3)]


def test_output_modes_and_exit_codes(workspace, capsys):
    (workspace / "good.md").write_text(f"> {QUOTE} ({PAGE_3})\n", encoding="utf-8")
    (workspace / "bad.md").write_text(
        f'> "Storage also provides reserve." ({PAGE_3})\n', encoding="utf-8"
    )
    (workspace / "plain.md").write_text("No quotations.\n", encoding="utf-8")
    failure = (
        "bad.md:1 not-found p.3 pdf/Annual Report.pdf: "
        '"Storage also provides reserve." (found on PDF p. 4)\n'
    )
    passed = "ok: 1/1 quotes verified (1 exact, 0 normalised, 0 skipped)\n"

    assert run(capsys, "good.md") == (0, passed)
    assert run(capsys, "plain.md") == (0, "ok: 0 quotes found\n")
    assert run(capsys, "good.md", "bad.md") == (
        1,
        failure + "failed: 1/2 quotes (1 passed, 1 failed, 0 skipped)\n",
    )
    assert run(capsys, "-q", "good.md") == (0, "")
    assert run(capsys, "-q", "good.md", "bad.md") == (1, failure)
    assert run(capsys, "-v", "good.md") == (
        0,
        f"good.md:1 exact p.3 pdf/Annual Report.pdf: {QUOTE}\n" + passed,
    )


def test_broken_page_citation_without_a_quotation_fails(workspace, capsys):
    (workspace / "note.md").write_text(
        "See [p. 9][far] and [the site][site].\n\n"
        "[far]: pdf/update.pdf#page=9\n[site]: https://example.org\n",
        encoding="utf-8",
    )
    code, out = run(capsys, "-q", "note.md")
    assert code == 1
    assert out == (
        "note.md:1 page-not-indexed far: page 9 is not indexed for pdf/update.pdf\n"
    )


def test_directories_are_searched_by_extension(workspace, capsys):
    for name in ("docs/a.md", "docs/sub/b.py", "docs/.cache/c.md", "docs/d.txt"):
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# %% [markdown]\n# > {QUOTE}\n\n> {QUOTE}\n")

    def files(*args: str) -> list[str]:
        payload = json.loads(run(capsys, "--json", *args)[1])
        return [Path(quote["path"]).as_posix() for quote in payload["quotes"]]

    assert files("docs") == ["docs/a.md", "docs/sub/b.py"]
    assert files("docs", "--ext", "py") == ["docs/sub/b.py"]
    # A hook passes every staged file, whatever its type.
    assert files("docs/d.txt", "docs/a.md") == ["docs/a.md"]


@pytest.mark.parametrize(
    "args",
    [
        ["--database", "absent.sqlite", "note.md"],
        ["note.md"],
        ["--database", "evidence.sqlite", "absent.md"],
        ["--database", "evidence.sqlite", "paper.tex"],
    ],
    ids=["no-database-file", "no-database", "no-file", "no-bib"],
)
def test_setup_errors_exit_2(args, workspace, capsys):
    (workspace / "note.md").write_text(f"> {QUOTE} ({PAGE_3})\n", encoding="utf-8")
    (workspace / "paper.tex").write_text(
        f"\\begin{{quote}}{TEX_QUOTE} \\cite[p.~1]{{review_2024}}\\end{{quote}}\n",
        encoding="utf-8",
    )
    assert main(["verify", "files", *args]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("tracecite: ")


def test_verify_files_needs_no_evidence_dependencies(workspace, monkeypatch, capsys):
    """The pre-commit hook installs core tracecite without sqlite-vec or torch."""
    (workspace / "note.md").write_text(f"> {QUOTE} ({PAGE_3})\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "sqlite_vec", None)
    assert run(capsys, "-q", "note.md") == (0, "")
