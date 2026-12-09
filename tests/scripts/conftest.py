"""scripts/ is not a package: its tests import the scripts by name."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
