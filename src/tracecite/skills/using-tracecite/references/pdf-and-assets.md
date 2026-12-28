# PDF Pages and Assets

## Physical-page retrieval

`tracecite page <source-path> [selector]` reads `pages.text` from SQLite. It does not rank or reopen the PDF. An omitted selector means physical page 1. A selector is a positive page, a closed range (`5-9`), an open range (`5-` or `-9`), or a comma-separated combination. Terms are expanded against the indexed pages, deduplicated, and returned in ascending order. `all` selects every indexed page and cannot be combined with another term. The whole selection is validated before anything is written to stdout, so a missing page cannot produce partial output.

Plain-text output for one page is the page text. Multiple pages are separated by physical-page delimiters. `--format json` always returns an ordered array. Each element holds the retained text, the printed label and extraction metadata, a `pdf_link`, one validated whole-page render or `null`, and validated figure crops. Each asset entry gives its database-relative identifier, validated local path, SHA-256, dimensions, labels, nearby text, and bounding box. A missing, escaped, or hash-mismatched asset fails before any JSON is printed.

`tracecite extract-pages <source-path> [selector] --output-dir <dir>` uses the same selector grammar and page-1 default. It verifies and opens the indexed PDF, writes only the selected pages, and writes a provenance manifest. The output directory must already exist, be a real directory, and be outside the source root. A source-hash mismatch, a PDF and index page-count mismatch, overlap, symlinks, or existing outputs are rejected. The PDF and manifest are staged together and rolled back together if promotion fails. The output belongs to the caller and is disposable.

## Assets

Unless sync runs with `--no-assets`, for every PDF page that is parsed, `sync._persist_assets()` writes one whole-page PNG (`pdf.render_page()`, through `page.get_pixmap()`) to `imgs/generations/<generation>/<source_pk>/page-{NNNN}.png`. It also writes one crop per embedded raster image on the page (`pdf.render_figure_crops()`, through `page.get_images()`, `extract_image()`, and `get_image_rects()`) to `imgs/generations/<generation>/<source_pk>/page-{NNN}-image-{NN}.png`. A new source renders into a staging directory in the same generation, which is renamed to the assigned `source_pk` before the asset rows are inserted. The `assets` table records each render and crop with its SHA-256, dimensions, and, for crops, bounding box.

Only embedded raster images are cropped. A figure drawn only with vector graphics has no crop; use the whole-page render.

Assets live under `imgs/` next to the database, not inside SQLite. Database rows and `doctor` validate asset paths and hashes by internal key, not by public source identity. Page JSON and PDF search results only resolve existing asset rows. Retrieval never regenerates a render or crop and never treats an unchecked database path as a filesystem path.
