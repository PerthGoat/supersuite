"""Run the SuperSlide editor or open a deck directly in presentation mode."""
import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(prog="superslide", description="SuperSlide, a terminal presentation editor.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("decks", nargs="*", type=Path, help="Open one or more .sslide decks or .txt/.md outlines")
    source.add_argument("--demo", action="store_true", help="Open a sample presentation")
    parser.add_argument("--present", action="store_true", help="Start in presentation mode")
    parser.add_argument("--export", type=Path, help="Export the first deck to .html or .txt")
    parser.add_argument("--config-dir", type=Path, help="Override the recovery directory's parent")
    args = parser.parse_args()
    try:
        from .deck import Deck, demo_deck, export_deck, load_deck

        paths = list(dict.fromkeys(path.expanduser().resolve() for path in args.decks))
        if args.export:
            if not (paths or args.demo):
                parser.error("--export needs a deck or --demo")
            if args.present:
                parser.error("--export and --present are mutually exclusive")
            if args.export.expanduser().resolve() in paths:
                raise ValueError("Choose a different path from the input deck.")
            slides = load_deck(paths[0]) if paths else demo_deck()
            print(f"Exported {export_deck(args.export, slides)}")
            return 0
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("SuperSlide needs an interactive terminal. Use --export for batch conversion.", file=sys.stderr)
            return 1
        from .app import SuperSlide

        if paths:
            editor = SuperSlide(load_deck(paths[0]), paths[0], config_dir=args.config_dir)
            editor.decks.extend(Deck(load_deck(path), path) for path in paths[1:])
        else:
            editor = SuperSlide(demo_deck() if args.demo else None, config_dir=args.config_dir)
        editor.run(present=args.present)
    except (ImportError, OSError, ValueError, RecursionError) as exc:
        print(f"SuperSlide: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
