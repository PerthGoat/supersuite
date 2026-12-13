"""Command-line entry point for SuperWrite."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="superwrite", description="SuperWrite, a terminal word processor.")
    parser.add_argument("files", nargs="*", help="Open .twp, .docx or UTF-8 .txt/.md documents")
    parser.add_argument("--demo", action="store_true", help="Open a formatted welcome document")
    parser.add_argument("--export", metavar="PATH", help="Export the first document without opening the editor")
    parser.add_argument("--config-dir", help="Override the settings and recovery directory")
    args = parser.parse_args(argv)
    try:
        from .app import SuperWrite, demo_document
        from .formats import export_document, load_document
        from .model import RichDocument
    except ImportError as exc:
        print(f"SuperWrite: missing dependency: {exc}.\nRun: py -m pip install -r requirements.txt", file=sys.stderr)
        return 1
    try:
        paths = list(dict.fromkeys(Path(name).expanduser().resolve() for name in args.files))
        if args.export:
            if not (paths or args.demo):
                parser.error("--export needs an input document or --demo")
            if Path(args.export).expanduser().resolve() in paths:
                raise ValueError("Choose a different path from an input document.")
            doc = load_document(paths[0]) if paths else demo_document()
            path = export_document(doc, args.export)
            print(f"Exported {path}")
            return 0
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("SuperWrite needs an interactive terminal. Use --export for batch conversion.", file=sys.stderr)
            return 1
        docs = [load_document(path) for path in paths]
        if args.demo:
            docs.append(demo_document())
        SuperWrite(docs or [RichDocument()], config_dir=args.config_dir).run()
    except Exception as exc:
        print(f"SuperWrite: {exc}", file=sys.stderr)
        return 1
    return 0
