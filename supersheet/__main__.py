"""Run SuperSheet from the command line."""
import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(prog="supersheet", description="SuperSheet, a terminal spreadsheet editor.")
    parser.add_argument("files", nargs="*", type=Path, help="Open one or more .ssheet or .csv files")
    parser.add_argument("--export", type=Path, help="Export the first sheet to .csv or .html")
    parser.add_argument("--config-dir", type=Path, help="Override the recovery directory's parent")
    args = parser.parse_args()
    try:
        from .sheet import load_sheet

        paths = list(dict.fromkeys(path.expanduser().resolve() for path in args.files))
        if args.export:
            if not paths:
                parser.error("--export needs an input sheet")
            if args.export.expanduser().resolve() in paths:
                raise ValueError("Choose a different path from the input sheet.")
            print(f"Exported {load_sheet(paths[0]).export(args.export)}")
            return 0
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("SuperSheet needs an interactive terminal. Use --export for batch conversion.", file=sys.stderr)
            return 1
        from .app import SheetTab, SuperSheet

        sheets = [load_sheet(path) for path in paths]
        editor = SuperSheet(sheets[0] if sheets else None, config_dir=args.config_dir)
        editor.tabs.extend(SheetTab(sheet) for sheet in sheets[1:])
        editor.run()
    except (ImportError, OSError, ValueError, RecursionError) as exc:
        print(f"SuperSheet: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
