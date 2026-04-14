"""MGIPSim glucose-insulin metabolism simulation engine."""
import sys
from pathlib import Path

# Add mgipsim directory to sys.path so pymgipsim internal imports work
_mgipsim_dir = str(Path(__file__).resolve().parent)
if _mgipsim_dir not in sys.path:
    sys.path.insert(0, _mgipsim_dir)

from .engine import MGIPSimEngine  # noqa: F401
