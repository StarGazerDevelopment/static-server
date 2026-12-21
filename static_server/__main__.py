"""Entry point for ``python -m static_server``."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main() or 0)
