"""Pytest configuration and fixtures for tradeextract tests.

This conftest adds the parent directory to sys.path so that tests can
import the application modules directly.
"""

import sys
from pathlib import Path

# Add the parent directory (the 'files' directory) to sys.path
# so that tests can import modules like 'schema', 'storage', etc.
_root = Path(__file__).parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))
