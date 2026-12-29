# Quotations in LaTeX

```bash
tracecite verify files paper.tex --bib references.bib --config <config-path>
```

## Form

```latex
\begin{quote}
``Exact quotation.'' \citep[p.~61]{key}
\end{quote}
```

- A quotation is a `quote` or `quotation` environment. Inline quotations in the running text are not checked.
- Its citation (`\cite`, `\citep`, `\citet`, `\parencite`, `\textcite`, and similar) stands inside the environment or in the paragraph before it. It names one key and a page: `p.~4` or `pp.~4--5`.
- Keep the quotation marks. A block in quotation marks without a usable citation fails, but a block without marks can be counted as skipped.
- `\input` files are not followed. Pass them as paths.

## Page

`p.~N` is PDF page `N`, or a page that prints `N` at the start or end of its first or last line. If no page prints it there, a page with `N` on a line of its own counts. The result reports the PDF page. Roman-numeral pages (`p.~ix`) and elided ranges (`pp.~23--4`) are not parsed; use the PDF page or a full range (`pp.~23--24`).

## Source

The PDF is the indexed source whose file name appears in the `file` field of the key in a `--bib` file (repeatable). If different indexed PDFs share that name, as editions of a report can, the content of the file itself decides. The file must then exist at the path in the `.bib` file; otherwise the quotation fails and the message names the candidates.

## Commands inside a quotation

The check converts the commands in the first row. It compares every other command as typed, so a correct quotation that uses one returns `not-found`.

| Commands | Result |
|---|---|
| `\emph{}`, `\textit{}`, `\textsubscript{}`, `\textsuperscript{}`, and other `\text...{}` commands around text; `\degree`, `\textdegree`, `\times`, `\ldots`, and `\dots`; `~`, `\,`, `\;`, and `\:`; `\%`, `\&`, `\$`, `\#`, and `\_`; `--`, `---`, and LaTeX quotation marks | Compared as plain text. `CO\textsubscript{2}` matches `CO2`. |
| `\SI{5}{GW}`, `\qty{5}{GW}` | Fails. Type `5~GW`. |
| `\textgreater{}`, `\textless{}`, `\textminus{}`, and other commands that print a symbol | Fails. Type `$>$`, `$<$`, or the character itself, such as `−`. |
| `$^{\circ}$` | Fails. Type `°`, `\degree`, or `\textdegree`. |
| `CO$_2$`, `m$^3$` | Fails. Type `CO\textsubscript{2}` and `m\textsuperscript{3}`. |
| `$-2$` | Fails if the page prints a minus sign (`−2`). Type `−` if the document compiles with it; otherwise check the sentence with `verify quote`. |
