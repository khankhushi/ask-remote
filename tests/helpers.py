import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("ASKREMOTE_PROFILE", str(ROOT / "profile.example.json"))
sys.path.insert(0, str(ROOT))
