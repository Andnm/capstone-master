import sys
from pathlib import Path

WV1 = Path(__file__).resolve().parents[1]
for p in (WV1, WV1 / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
