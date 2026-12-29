# Quotation Checks

These rules apply to `verify quote`, `verify files`, and `verify report`. A check reads only the indexed page text, so run `sync` after a source file changes.

## Matching

`tracecite verify quote <source-path> <physical-page> <quote>` checks, in order:

1. an exact substring match against `pages.text`;
2. a normalised match that collapses all whitespace, straightens curly single and double quotes, treats `º` as `°` and the hyphens `‐` and `‑` as `-`, ignores spaces around `×`, folds case, and drops soft hyphens, against the page text normalised the same way;
3. otherwise `not-found`.

The normalised match also resolves two things the page text leaves open:

- A hyphen at a line end matches a hyphen, or nothing between two letters. `uti-` + `lization` matches `utilization`, and `load-` + `shedding` matches `load-shedding`. A number range such as `10-` + `20` matches only with its hyphen.
- A marked omission in the quotation stands for any whole words, but the passages around it must all occur, in order, on the cited pages. The marks are `...` and `…`, alone or in square brackets, and `\ldots` or `\dots` in LaTeX.

A changed word never matches. Neither end of a quotation may cut a word, a line-wrapped word, or a number across `,` or `.`, or drop a `-`, `−`, or `+` sign before a digit, also in an `exact` match: `66` does not match `366`, `816` does not match `3,816`, `4` does not match `0.4`, and `2°C` does not match `−2°C`. A full stop or comma typed after the last digit ends the number, so `rise to 3.` does match `rise to 3.7 GW`. A contiguous page range such as `4-5` checks a quotation that crosses a page break. The check ignores chunk boundaries, so a quotation can span two chunks.

`scientific-caveats.md` lists wrong quotations that pass and correct quotations that fail.

## Statuses

| Status | Meaning |
|---|---|
| `exact`, `normalised` | The quotation passes. |
| `not-found` | The words are not on the cited page. `found on PDF p. N` names a page of the same PDF that holds them. |
| `structural-error` | The quotation is empty or has no usable citation, for example a link to a local PDF without `#page=<N>`. The message says why. |
| `page-not-indexed`, `source-not-indexed` | The page or the source is not in the database. |
| `skipped` | `verify files` only: the block is neither cited nor in quotation marks, such as a callout, or its source is not a local PDF page, such as a workbook or a web link inside the blockquote. |

Skipped blocks do not fail, so read their number in the summary line.

## Output and exit status of `verify files`

The command accepts files and directories. It searches directories for the `--ext` extensions, except in hidden subdirectories. It never writes to the files.

| Output | All pass | Failure |
|---|---|---|
| default | one summary line | one line for each failure, and a summary line |
| `-q` | nothing | one line for each failure |
| `-v` | every quotation with its source, and a summary line | the same |
| `--json` | every quotation, the counts, and `ok` | the same |

Exit status `0` means that every checked quotation passed, `1` that a quotation or a cited page failed, and `2` a usage or database error, such as a missing database or a LaTeX citation without `--bib`. `verify quote` exits `0` only for `exact` and `normalised`, and `2` for a page or source that is not indexed.

## Pre-commit hook

TraceCite provides a `tracecite-verify` hook in `.pre-commit-hooks.yaml` (zero extra dependencies, because verification reads SQLite directly without `sqlite-vec` or `torch`). Add `--bib references.bib` when checking `.tex` files; contributors without a local database can set `SKIP=tracecite-verify`:

```yaml
- repo: https://github.com/yasirroni/tracecite
  rev: v0.0.9  # replace with the release tag
  hooks:
    - id: tracecite-verify
      args: [--config, tracecite.toml]
```
