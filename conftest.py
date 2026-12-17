"""Make tests import the working tree, not a stale installed copy.

Without this, `python -m pytest` in an environment that has an older
`repocheck` installed silently tests site-packages instead of `src/`.
"""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
