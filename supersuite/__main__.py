"""Command-line entry point for the SuperSuite app picker."""
import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(prog="supersuite", description="SuperSuite, a terminal app launcher.")
    parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("SuperSuite needs an interactive terminal.", file=sys.stderr)
        return 1
    try:
        from .launcher import run_launcher
    except ImportError as exc:
        print(f"SuperSuite: missing dependency: {exc}.\nRun: py -m pip install -r requirements.txt", file=sys.stderr)
        return 1
    run_launcher()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
