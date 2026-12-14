"""Make the nested Django package importable from the repository root."""

import sys
from pathlib import Path


_PROJECT_ROOT = Path(__file__).resolve().parent
_DJANGO_PACKAGE = _PROJECT_ROOT / "SoftMart"

if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

if _DJANGO_PACKAGE.is_dir() and str(_DJANGO_PACKAGE) not in __path__:
    __path__.append(str(_DJANGO_PACKAGE))
