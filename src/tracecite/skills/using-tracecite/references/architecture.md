# Architecture

Read this before changing TraceCite itself.

## Module layout

```text
tracecite/
  pyproject.toml, uv.lock   # locked dependency truth
  src/tracecite/
    cli.py                  # command parser and router for every subcommand
    __main__.py             # python -m tracecite
    skills/                 # bundled agent skills, copied by `tracecite skills install`
    evidence/
      commands.py           # sync, search, page, extract-pages, verify, prune, doctor
      config.py             # profile TOML loading
      manifest.py           # [[source]]/[[include]]/[[exclude]] rules and source selection
      paths.py              # root-relative path normalisation and file hashing
      parsers/
        base.py             # ParsedPage, ParsedChunkUnit, ParseResult, units_from_layout
        pdf.py              # PyMuPDF extraction with OCR fallback, page render, figure crops
        markdown.py
        workbook.py         # OOXML worksheet and A1-range extraction
      chunking.py           # character-budget grouping, normalisation, hashing
      embedding.py          # sentence-transformers embedding model
      schema.py             # versioned schema, connect, ensure_schema
      sync.py               # incremental synchronisation and prune apply
      vector_backend.py     # SqliteVecBackend: all vec0 queries
      page_selection.py     # physical page selector grammar
      page_output.py        # validated page and crop result payloads
      page_extraction.py    # selected-page derivative PDFs and manifests
      source_links.py       # schema-v3 source-link registry
      verify.py             # quotation matching, Markdown scanning, verify report
      verify_files.py       # verify files: LaTeX, BibTeX, and Jupytext input
  tests/                    # pytest suite; fixtures in tests/fixtures/
```

## Layering

```text
parsers/{pdf,markdown,workbook}.py  -- format-specific extraction, no SQL
        |
chunking.py                         -- format-agnostic grouping and identity hashing, no SQL
        |
sync.py                             -- the only module that writes evidence rows
        |
vector_backend.py                   -- the only module that queries vec0 (schema.py creates the table)
```

- `commands.py` and `sync.py` reach vectors only through `SqliteVecBackend` (`upsert`, `delete`, `search`, `integrity_check`).
- `pages` rows are the retained parser output. A chunker- or normalisation-only change rebuilds chunk units from `pages.layout_json` (`pdf.units_from_page_layout` for PDFs, `base.units_from_layout` for Markdown and workbooks) without reopening the source file.

## PDF extraction

`parsers/pdf.py` uses PyMuPDF. For each physical page, `page.get_text("blocks")` is filtered to text blocks and sorted into reading order by `round(y0, 1)`, then `round(x0, 1)`. Each block becomes one `ParsedChunkUnit` with the positional `logical_key` `page{NNNN}-block{NNN}`. A heading heuristic (`_looks_like_heading`: short, with no trailing sentence punctuation) sets `heading_path` for the body blocks that follow, until the next heading-like block.

A page with fewer than 20 extracted characters is treated as scanned. It goes through PyMuPDF OCR first and then the Tesseract CLI, and `pages.extraction_method` records the stage that produced the text.

The page `layout_json` stores every block's text, bbox, `heading_path`, and offsets, so a chunker- or normalisation-only change rebuilds the same units with `pdf.units_from_page_layout()` without reopening the PDF.

`chunking.group_units()` merges adjacent units on the same `physical_page` while the chunk stays under `--max-chunk-chars` (default 1200). A new `heading_path` starts a new chunk once the chunk holds body text. Consecutive headings, including short lines the parser takes for headings, therefore join the section that follows, even when its first unit alone exceeds the budget. A chunk shorter than a sixth of the budget then takes in the following sections on the same page while it stays within the budget, and reports the heading path they share. A chunk of only digits, such as a lone page number, is dropped. PDF chunks never span two pages.

## Markdown extraction

`parsers/markdown.py` parses the `#` to `######` heading hierarchy and blank-line-separated paragraphs. A paragraph longer than `DEFAULT_MAX_UNIT_CHARS = 2400` is split on whitespace, so `chunking.group_units()` never splits a unit. The `logical_key` is `<heading-path>#<heading-occurrence>:p<paragraph-index>`, with a `:sub{n}` suffix for each part of a split paragraph, so it survives line shifts elsewhere in the document. A Markdown source gets one synthetic `pages` row (`physical_page = 1`) holding the full text and a `layout_json` unit list.

## Package rules

- The CLI never infers a project checkout. Corpus commands take `--root`, `--manifest`, `--database`, and `--model-cache-dir`, or a named profile. Read-only commands need only the database and their path and page arguments. A host may supply defaults, but the package stays repository-neutral.
- Do not add aliases for old package or command names.
- Help commands stay lightweight. They must not import or touch parsers, PDF or OCR code, embeddings, sqlite-vec, manifests, databases, projects, caches, or the network.

## Out of scope by design (do not reintroduce)

- An approximate-nearest-neighbour index. Retrieval runs exact k-NN through `SqliteVecBackend`; see `references/retrieval.md`.
- A second document store (JSONL, a `document.json` per file, LanceDB, or DuckDB as the live index). `pages` and `chunks` in the SQLite database are the only retained parsed representation.
- Deterministic hash vectors in place of real semantic embeddings.
- Code, notebook, YAML, or JSON parser adapters, and a Rust extension or sidecar, until a representative fixture shows that the pure-Python, PyMuPDF, and SQLite path is not enough. A new adapter returns a `ParseResult` from `parsers/base.py` and is registered in `sync._parser`.
