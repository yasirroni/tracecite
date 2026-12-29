# Quotations in Markdown, Jupytext, and Reports

```bash
tracecite verify files notes/ docs/page.py --config <config-path>
```

## Form

```markdown
> "Exact quotation." ([p. 61](sources/report.pdf#page=61))
```

- A quotation is a blockquote. Its citation is an inline link or a reference label to a local `<path>#page=<N>`, percent-encoded or not. `<path>` is relative to the folder of the file that holds the link, not to the source root.
- A quotation must occur on every page cited after it in its own blockquote. If there is none, it takes the only page cited in the paragraph or list item before the blockquote.
- A blockquote can hold several quotations, each with its own citation.
- A reference label that names an unindexed page fails even without a quotation. Inline links outside blockquotes are not checked.

In a Jupytext percent-format `.py` file, the same rules apply to the commented lines of `# %% [markdown]` cells. Other cells are not read.

## Report verification

`tracecite verify report <report.md> --root <dir> --database <db>` reads Markdown reference definitions whose destinations hold a local path plus `#page=<PAGE>`, and inline citations (`[text][<label>]`). Labels are opaque. For every citation in the body it checks that a matching definition exists, that the definition's path resolves (relative to the report's directory) to an indexed source, and that the cited page is indexed.

Blockquotes bind to their citations as in `verify files`, but a report may hold no other blockquotes: one that `verify files` would skip is a structural error here, as is an ambiguous, missing, or empty quote association. Each quote result gives the bound `citation_key` and resolved `source_path`, or `null` when no unique binding exists. Report verification never writes to the report.

With `--source-links docs/source-links.toml`, report verification also confirms that every cited source path has exactly one schema-v3 registry entry keyed by `local_path`. It never edits the registry or the report. `routing-documentation-source-links` owns the registry schema: a `[[source]]` array of tables with `name`, `local_path`, `public_url`, and an optional opaque `metadata` table.
