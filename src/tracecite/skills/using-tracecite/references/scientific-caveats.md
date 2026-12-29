# Scientific Caveats

A pass shows that the words are in the indexed text of the cited page. It does not show that the quotation is fair, that the source is the right one, or that the claim follows.

## Wrong quotations that pass

| Quotation | The page prints | Status |
|---|---|---|
| `816 MW` | `3 816 MW`, with a space in the number | `exact` |
| `2°C` | `–2°C` with an en dash, or `− 2°C` with a space | `exact` |
| `rise to 3.` | `rise to 3.7 GW` | `exact` |
| `$81/MWh` | `-$81/MWh` | `exact` |
| `10 mW` | `10 MW` | `normalised`, because case is ignored |
| `provide this damping effect` | `do not provide this damping effect` | `exact` |
| `there is ... enough supply` | `there is not enough supply` | `normalised` |

Read the whole sentence on the page before you quote part of it. Compare each number, sign, unit, qualifier, and scope condition with the page, and read the words that an omission leaves out.

## Correct quotations that fail

| Cause | Action |
|---|---|
| The PDF text attaches a footnote number to a word (`models35`). | Compare with the page, and report that the check cannot confirm the quotation. Do not add the digits. |
| A footnote number follows the full stop after a number (`2030.15`), and the quotation ends at `2030`. | Check on the page that the digits are a footnote, then include the full stop: `2030.` |
| Another character is typed: `CO₂` for `CO2`, `2006-07` for `2006–07`, or `-2°C` for `−2°C`. | Copy the text from `tracecite page`. |
| A LaTeX command is not converted. | See `quotations-in-latex.md`. |
| The PDF text of an equation is garbled. | Compare with the page render, and report that the check cannot confirm the quotation. |

Never change the words of a source to make a check pass.

## Page text that can be wrong

- **OCR.** The page text is OCR output when `extraction_method` in `tracecite page --format json` contains `ocr`. Its letters and digits can be wrong, so neither a pass nor a failure is reliable. Compare with `page_render`, or open the page if that field is `null`.
- **Tables and figures.** The page text does not keep the rows and columns of a table or the axes of a figure. A number can be on the page and belong to another row, year, or scenario. Read it from the render.
- **Workbooks.** The database holds the stored result of a formula, which can be out of date. Quotation checks do not apply to workbooks.

## Source and claim

- Check the edition in `source_path`. If only one of two editions with the same file name is indexed, a LaTeX key for the other edition is checked against it, and passes if the words are there.
- Check that the scenario, region, period, and unit of the quoted sentence are those of the claim. They often stand on a neighbouring page or in a table note.
- Paraphrases, inline quotations, and `skipped` blocks are never checked. Compare them with the page yourself.
