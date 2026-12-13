import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import design_icon

if __name__ == "__main__":
    design_icon.main()
