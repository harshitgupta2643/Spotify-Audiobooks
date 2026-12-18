"""Allow running via `python3 -m studio`."""

import sys

from studio.cli import main

if __name__ == "__main__":
    sys.exit(main())
