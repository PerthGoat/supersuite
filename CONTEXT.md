# SuperSuite development context

SuperSuite is a Python terminal suite with a word processor (`superwrite`), spreadsheet (`supersheet`), presentation editor (`superslide`), and launcher (`supersuite`). Each app can be started with `python -m <package>` or its Windows `launch-*.cmd` script. The editors use prompt_toolkit and Pillow. Keep Python 3.10 compatibility as configured in `pyrightconfig.json`.

## Shared editor UI

SuperWrite's dropdown menu was the basis for all three editors. `terminal_ui.py` owns `SuiteMenu`, the common palette, title and tab rows, and file shortcuts. Each editor defines its command groups in `menu_items()`, with app-specific actions and context. The order is File, Edit, Search, Insert, Format, View, Tools, Window, and Help. F10 opens the menus, Left/Right switches groups, Up/Down selects commands, Enter runs one, and Esc returns to the previous editing surface. The direct accelerators are Alt+F/E/S/R/O/V/T/W/H. Alt+R opens Insert so Alt+I can stay Italic. Keep menu mouse and keyboard behavior in the shared component.

Ctrl+N/O/S, F4, F7, and Ctrl+Q mean New, Open, Save, Save As, Close, and Exit in all three editors. Shared editing shortcuts cover undo/redo, clipboard, find/replace/go-to, bold/italic/underline, Help, and trueRender. SuperSlide moved slide creation and deletion to Alt+N and Alt+D so Ctrl+N and F7 apply to decks. F2 still opens a new deck as an alias. F5 remains Present in SuperSlide and Check spelling in SuperWrite and SuperSheet. Presentation mode uses its own navigation and omits editor menus.

`SuiteDialogs` provides shared form behavior for SuperSheet and SuperSlide. SuperWrite has dialog features of its own, including the font picker and document/object focus restoration. `SuiteMenu.add_bindings` registers shortcuts directly from the specified menu groups. Keep mode-specific bindings with their editors. Prompt_toolkit checks the active modal area when dispatching mouse events. Stripping the underlying menu's handlers while drawing a dialog previously lost clicks just after dismissal. `SuiteLayout` prunes stale focus history. `true_render.py` supplies the inline split/full preview and modal snapshot.

File > Open recent is a shared submenu (`terminal_ui.RecentMenu`). Each editor keeps up to eight successful opens in `recent.json` in its settings directory using `suite_files.RecentFiles`. Startup files are included and selecting an entry uses the editor's normal open flow. A write failure leaves the session list usable.

## Documents and images

The native formats are `.twp`, `.ssheet`, and `.sslide`. `suite_files.py` handles atomic writes and recovery helpers. Full-screen editing state, undo history, and recovery are separate from exports. `superwrite/objects.py` owns image import and color ASCII rendering. SuperSheet attaches images to cells while retaining their values and formula behavior. SuperSlide displays its image below the text in the editor and presentation. Native files embed image data, trueRender paints bitmaps, and HTML exports keep the ASCII art. Older decks with images and without explicit dimensions still load.

## Editing and recovery

Each open document owns an independent `Recovery` in `suite_files.py`. Recovery entries are discovered by their source metadata, so existing SuperWrite snapshots with hashed filenames still work. Saving a recovered copy must protect the destination from cleanup. The editors own bounded undo histories. SuperSlide clears duplicate text-buffer history and tracks each field's pre-edit caret. Keep references to loaded sheets and decks in their tabs so closing them can release memory.

SuperWrite bulk replacement copies spans in one pass and remaps bookmarks and object anchors. SuperSheet sorts only occupied cells within the requested range, including formatting and images. `tests/test_fuzz.py` uses fixed seeds and reference implementations to check these optimizations, rich editing, rendering, and native file validation.

In SuperSheet, click or drag on the grid to insert references into the active formula draft. The edit address stays fixed. While dragging, the formula bar updates the reference in place. Releasing over a valid target finalizes one formula-bar undo step. Releasing over an incompatible grid target restores the draft. Column and row headers produce references such as `B:D` and `2:4`, which aggregates resolve using the sheet limits and the same sparse evaluation as rectangular ranges. Without a formula edit, the same grid gestures select cells, rows, or columns.

SuperSheet stores sparse column widths, alignments and number formats in `Sheet.columns` (`supersheet/sheet.py`). Native saves and recovery use version 4 when column settings are present. Older sheets keep their original defaults. Column settings stay with the column when moving cells. Cell-specific number formats override the column default until a column number format is applied. Cell and column changes share one undo history. CSV keeps calculated values, while HTML and trueRender use the display settings.

In `supersheet/grid.py`, drag the divider in a column header to resize. A divider in a whole-column selection resizes the selected columns together on release. Other header gestures keep their selection and formula behavior. Format > Columns (F9) edits the columns intersecting the selection, including future rows. `supersheet/columns.py` handles the dialog and AutoFit. Insert > AutoSum writes a SUM formula in a free cell. Range statistics count filled cells and summarize numeric values.

SuperSheet uses one prompt_toolkit clipboard for the grid and formula bar (`supersheet/clipboard.py`). A `CellBlock` retains the sparse rectangle and publishes raw cell text as quoted tab-separated rows through pyperclip. Matching terminal paste events reuse the block after newline normalization, preserving blank cells, formulas, notes, styles and images. A failed desktop write keeps the latest cut available locally. Tests with injected input use the in-memory clipboard.

SuperSheet draws a square fill handle at the right edge of a selected formula cell (`supersheet/grid.py`). Dragging previews one row or column, with Esc to cancel. Edit > Fill down (Ctrl+D) and Fill right (Ctrl+R) extend the top row or left column of a selected cell range. `Sheet.fill` replaces the destinations in one undo batch. `supersheet/formulas.py` translates relative references and range endpoints, honors `$` anchors, and yields `#REF!` for references shifted off the sheet. These formulas are saved as ordinary cell text.

Formula-bar clicks and edit selections highlight references using the formula lexer in `supersheet/formulas.py`. The terminal grid can temporarily reveal a distant reference while retaining the formula cell and its scroll position. trueRender also draws the reference highlight. Grid gestures during formula editing still insert references at the caret.

## Verification

Activate the environment containing the development dependencies before running `python -m unittest discover -s tests` and `python -m pyright`. Pyright uses the active interpreter. Use the same interpreter for Pylance. Editor tests exercise prompt_toolkit with pipe input and dummy output. Check the rendered terminal with both pointer and keyboard for interaction changes.
