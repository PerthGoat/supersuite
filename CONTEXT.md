# SuperSuite development context

SuperSuite is a Python terminal suite with a word processor (`superwrite`), spreadsheet (`supersheet`), presentation editor (`superslide`), and launcher (`supersuite`). Each app can be started with `python -m <package>` or its Windows `launch-*.cmd` script. The editors use prompt_toolkit and Pillow. Keep Python 3.10 compatibility as configured in `pyrightconfig.json`.

## Shared editor UI

SuperWrite's dropdown menu was the basis for all three editors. `terminal_ui.py` owns `SuiteMenu`, the common palette, title and tab rows, and file shortcuts. Each editor defines its command groups in `menu_items()`, with app-specific actions and context. The order is File, Edit, Search, Insert, Format, View, Tools, Window, and Help. F10 opens the menus, Left/Right switches groups, Up/Down selects commands, Enter runs one, and Esc returns to the previous editing surface. The direct accelerators are Alt+F/E/S/R/O/V/T/W/H. Alt+R opens Insert so Alt+I can stay Italic. Keep menu mouse and keyboard behavior in the shared component.

Ctrl+N/O/S, F4, F7, and Ctrl+Q mean New, Open, Save, Save As, Close, and Exit in all three editors. Shared editing shortcuts cover undo/redo, clipboard, find/replace/go-to, bold/italic/underline, Help, and trueRender. SuperSlide moved slide creation and deletion to Alt+N and Alt+D so Ctrl+N and F7 apply to decks. F2 still opens a new deck as an alias. F5 remains Present in SuperSlide and Check spelling in SuperWrite and SuperSheet. Presentation mode uses its own navigation and omits editor menus.

`SuiteDialogs` provides shared form behavior for SuperSheet and SuperSlide. SuperWrite has dialog features of its own, including the font picker and document/object focus restoration. `SuiteLayout` keeps the focus history free of stale windows. `true_render.py` supplies the inline split/full preview and modal snapshot. Keep the formula grid, slide outline, and document canvas distinct while sharing the surrounding UI.

## Documents and images

The native formats are `.twp`, `.ssheet`, and `.sslide`. `suite_files.py` handles atomic writes and recovery helpers. Full-screen editing state, undo history, and recovery are separate from exports. `superwrite/objects.py` owns image import and color ASCII rendering. SuperSheet attaches images to cells while retaining their values and formula behavior. SuperSlide displays its image below the text in the editor and presentation. Native files embed image data, trueRender paints bitmaps, and HTML exports keep the ASCII art. Older decks with images and without explicit dimensions still load.

## Verification

Run the unit and integration suite with `python -m unittest discover -s tests`. Editor integration tests exercise the prompt_toolkit input and render path with pipe input and dummy output. For layout or interaction changes, also check the rendered terminal with both pointer and keyboard. This workspace copy omits `texteditor_cmdline.py`, a legacy SuperWrite entry point referenced by one integration test and pyright's include list.
