#!/usr/bin/env python3
"""CLI entry point for the Gambio supplier CSV importer."""

import sys

from gambio_importer.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
