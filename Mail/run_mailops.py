"""
Embeddable-Python-safe entry point for MailOps.
Ensures the project root is on sys.path before importing backend modules.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.main import run_server

if __name__ == "__main__":
    run_server()
