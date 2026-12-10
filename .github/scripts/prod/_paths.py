"""
Puts .github/scripts/helpers on the import path, so a production script run as
`python .github/scripts/prod/<script>.py` (GitHub Actions or locally, from the
repo root) can import the shared helpers: api_fetch, rest_edge, names, io_utils.

Also forces stdout to UTF-8 (prod scripts print ✓, ·, – etc.). This block was
copy-pasted into 8 scripts; it lives here now and runs once, because every
prod script imports _paths FIRST, before any print.

Every script in prod/ imports this first:  import _paths  # noqa: F401
"""
import os
import sys

HELPERS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "helpers")
if HELPERS_DIR not in sys.path:
    sys.path.insert(0, HELPERS_DIR)

# GitHub Actions / Windows consoles can hand us a non-UTF-8 stdout, which
# crashes on the ✓/·/– characters the scripts print. Reconfigure once here.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")
