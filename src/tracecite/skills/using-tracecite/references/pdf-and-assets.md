# PDF Parsing, Assets, and Verification

## PDF extraction

`parsers/pdf.py` uses PyMuPDF. For each physical page, `page.get_text("blocks")` is filtered to text blocks and sorted into reading order by `round(y0, 1)`, then `round(x0, 1)`. Each block becomes one `ParsedChunkUnit` with the positional `logical_key` `page{NNNN}-block{NNN}`. A heading heuristic (`_looks_like_heading`: short, with no trailing sentence punctuation) sets `heading_path` for the body blocks that follow, until the next heading-like block.

A page with fewer than 20 extracted characters is treated as scanned. It goes through PyMuPDF OCR first and then the Tesseract CLI, and `pages.extraction_method` records the stage that produced the text.

The page `layout_json` stores every block's text, bbox, `heading_path`, and offsets, so a chunker- or normalisation-only change rebuilds the same units with `pdf.units_from_page_layout()` without reopening the PDF.

`chunking.group_units()` merges adjacent units on the same `physical_page` while the chunk stays under `--max-chunk-chars` (default 1200). A new `heading_path` starts a new chunk once the chunk holds body text. Consecutive headings, including short lines the parser takes for headings, therefore join the section that follows, even when its first unit alone exceeds the budget. A chunk shorter than a sixth of the budget then takes in the following sections on the same page while it stays within the budget, and reports the heading path they share. A chunk of only digits, such as a lone page number, is dropped. PDF chunks never span two pages.

## Markdown extraction

`parsers/markdown.py` parses the `#` to `######` heading hierarchy and blank-line-separated paragraphs. A paragraph longer than `DEFAULT_MAX_UNIT_CHARS = 2400` is split on whitespace, so `chunking.group_units()` never splits a unit. The `logical_key` is `<heading-path>#<heading-occurrence>:p<paragraph-index>`, with a `:sub{n}` suffix for each part of a split paragraph, so it survives line shifts elsewhere in the document. A Markdown source gets one synthetic `pages` row (`physical_page = 1`) holding the full text and a `layout_json` unit list.

## Physical-page retrieval

`tracecite page <source-path> [selector]` reads `pages.text` from SQLite. It does not rank or reopen the PDF. An omitted selector means physical page 1. A selector is a positive page, a closed range (`5-9`), an open range (`5-` or `-9`), or a comma-separated combination. Terms are expanded against the indexed pages, deduplicated, and returned in ascending order. `all` selects every indexed page and cannot be combined with another term. The whole selection is validated before anything is written to stdout, so a missing page cannot produce partial output.

Plain-text output for one page is the page text. Multiple pages are separated by physical-page delimiters. `--format json` always returns an ordered array. Each element holds the retained text, the printed label and extraction metadata, a `pdf_link`, one validated whole-page render or `null`, and validated figure crops. Each asset entry gives its database-relative identifier, validated local path, SHA-256, dimensions, labels, nearby text, and bounding box. A missing, escaped, or hash-mismatched asset fails before any JSON is printed.

`tracecite extract-pages <source-path> [selector] --output-dir <dir>` uses the same selector grammar and page-1 default. It verifies and opens the indexed PDF, writes only the selected pages, and writes a provenance manifest. The output directory must already exist, be a real directory, and be outside the source root. A source-hash mismatch, a PDF and index page-count mismatch, overlap, symlinks, or existing outputs are rejected. The PDF and manifest are staged together and rolled back together if promotion fails. The output belongs to the caller and is disposable.

## Quotation verification

`tracecite verify quote <source-path> <physical-page> <quote>` checks, in order:

1. an exact substring match against `pages.text`;
2. a normalised match that collapses all whitespace, straightens curly single and double quotes, treats `º` and `˚` as `°`, folds case, and drops soft hyphens, against the page text normalised the same way;
3. otherwise `not-found`.

The normalised match also resolves two things the page text leaves open:

- A hyphen at a line end matches a hyphen, or nothing between two letters. `uti-` + `lization` matches `utilization`, and `load-` + `shedding` matches `load-shedding`. A number range such as `10-` + `20` matches only with its hyphen.
- A marked omission in the quotation stands for any whole words, but the passages around it must all occur, in order, on the cited pages. The marks are `...` and `…`, alone or in square brackets, and `\ldots` or `\dots` in LaTeX. Read the omitted words yourself, because nothing checks that leaving them out keeps the meaning.

A changed word never matches, and neither end of a quotation may cut a word or number, also in an `exact` match. A footnote number that the PDF text attaches to a word (`Mackay244`) does not match the word alone, because the text does not show that it is a footnote. An empty quotation is `structural-error`. A page outside the indexed pages is `page-not-indexed`, and an unindexed source is `source-not-indexed`; both exit with status `2`. Only `exact` and `normalised` exit with status `0`. The check ignores chunk boundaries, so a quotation can span two chunks.

## File verification

`tracecite verify files <path>...` checks the quotations in `.md`, `.tex`, and Jupytext percent-format `.py` files, and in directories, which are searched for the `--ext` extensions except in hidden subdirectories. It never writes to them.

| Output | All pass | Failure |
|---|---|---|
| default | one summary line | one line for each failure, and a summary line |
| `-q` | nothing | one line for each failure |
| `-v` | every quotation with its source, and a summary line | the same |
| `--json` | every quotation, the counts, and `ok` | the same |

Exit status `0` means that every checked quotation passed, `1` that a quotation or a cited page failed, and `2` a usage or database error, such as a missing database or a LaTeX citation without `--bib`.

**Markdown and Jupytext.** A quotation must occur on every page cited after it in its own blockquote. If there is none, it takes the only page cited in the paragraph or list item before the blockquote. Citations are inline links or reference labels to a local `<path>#page=<N>`, percent-encoded or not. A blockquote can hold several quotations, each with its own citation. In a `.py` file, only the commented lines of `# %% [markdown]` cells are read. Reference labels that name an unindexed page fail even without a quotation.

**LaTeX.** A quotation is a `quote` or `quotation` environment. Its citation (`\cite`, `\citep`, `\citet`, `\parencite`, `\textcite`, and similar) stands inside the environment or in the paragraph before it, and names one key and a page. The PDF is the indexed source whose file name appears in the `file` field of the key in a `--bib` file (repeatable). If different indexed PDFs share that name, as editions of a report can, the content of the file itself decides, so it must exist at the path in the `.bib` file; otherwise the quotation fails. `p.~N` is PDF page `N`, or a page that prints `N` at the start or end of its first or last line. If no page prints it there, a page with `N` on a line of its own counts. The result reports the PDF page. `\input` files are not followed; pass them as paths.

**Status.** Beyond the quotation statuses, `structural-error` means that the quotation has no usable citation, for example a link to a local PDF without `#page=<N>`, and the message says why. `skipped` marks a block that is neither cited nor in quotation marks, such as a callout, or one whose source is not a local PDF page, such as a workbook or a web link inside the blockquote. Skipped blocks do not fail, so read their number in the summary line.

A local pre-commit hook can run the command on staged files, because it accepts files of any type and exits non-zero only on failure:

```yaml
- repo: local
  hooks:
    - id: tracecite-verify
      name: verify quotations
      entry: tracecite verify files --config tracecite.toml --bib references.bib
      language: system
      files: \.(md|tex|py)$
```

## Report verification

`tracecite verify report <report.md> --root <dir> --database <db>` reads Markdown reference definitions whose destinations hold a local path plus `#page=<PAGE>`, and inline citations (`[text][<label>]`). Labels are opaque. For every citation in the body it checks that a matching definition exists, that the definition's path resolves (relative to the report's directory) to an indexed source, and that the cited page is indexed.

Blockquotes bind to their citations as in `verify files`, but a report may hold no other blockquotes: one that `verify files` would skip is a structural error here, as is an ambiguous, missing, or empty quote association. Each quote result gives the bound `citation_key` and resolved `source_path`, or `null` when no unique binding exists. Report verification never writes to the report.

With `--source-links docs/source-links.toml`, report verification also confirms that every cited source path has exactly one schema-v3 registry entry keyed by `local_path`. It never edits the registry or the report. `routing-documentation-source-links` owns the registry schema: a `[[source]]` array of tables with `name`, `local_path`, `public_url`, and an optional opaque `metadata` table.

## Assets

Unless sync runs with `--no-assets`, for every PDF page that is parsed, `sync._persist_assets()` writes one whole-page PNG (`pdf.render_page()`, through `page.get_pixmap()`) to `imgs/generations/<generation>/<source_pk>/page-{NNNN}.png`. It also writes one crop per embedded raster image on the page (`pdf.render_figure_crops()`, through `page.get_images()`, `extract_image()`, and `get_image_rects()`) to `imgs/generations/<generation>/<source_pk>/page-{NNN}-image-{NN}.png`. A new source renders into a staging directory in the same generation, which is renamed to the assigned `source_pk` before the asset rows are inserted. The `assets` table records each render and crop with its SHA-256, dimensions, and, for crops, bounding box.

Only embedded raster images are cropped. A figure drawn only with vector graphics has no crop; use the whole-page render.

Assets live under `imgs/` next to the database, not inside SQLite. Database rows and `doctor` validate asset paths and hashes by internal key, not by public source identity. Page JSON and PDF search results only resolve existing asset rows. Retrieval never regenerates a render or crop and never treats an unchecked database path as a filesystem path.
