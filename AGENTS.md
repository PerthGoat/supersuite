# Developing SuperSuite

Read [CONTEXT.md](CONTEXT.md) before starting work. Check the current code and tests before relying on earlier notes. If the workspace contains `todos.md` for an active job, preserve the task description and only check off work that is complete and verified.

Keep the terminal editors consistent. Use `terminal_ui.py` for the common menu bar, title and tab rows, palette, shortcuts, and dialogs. Keep menu groups in the same order and put equivalent commands in the same group with recognizable wording. Give equivalent commands the same keyboard shortcut when it fits all three apps. Check for collisions with menu accelerators, application-specific modes, and text entry. Keep file formats, editing behavior, and application-specific controls in their own packages.

Reuse existing models and helpers. Preserve behavior for old files, backups, recovery snapshots, and undo/redo when changing editor or persistence code. Add focused regression tests for behavior affected by a change.

Install dependencies with `python -m pip install -r requirements-dev.txt`. From the workspace root, run `python -m unittest discover -s tests` and `python -m pyright`. Run targeted tests while iterating. For UI changes, launch the affected editors, test keyboard and mouse paths, and inspect the rendered terminal. Verify focus restoration after closing menus or dialogs. When working in the Windows desktop job environment, capture screenshots of meaningful states. Report any check failures with their cause.

Maintain `CONTEXT.md` throughout substantive work. Update it when decisions, constraints, or known issues change, and review it before handing off. Record durable goals, architectural decisions, compatibility constraints, and unresolved work with pointers into the code. Correct stale information and consolidate repeated notes. Keep the entire file below **20,000 characters**, including headings and whitespace. Verify the limit with `python -c "from pathlib import Path; assert len(Path('CONTEXT.md').read_text(encoding='utf-8')) < 20000"`. Avoid recording credentials, user data, or temporary machine paths.
