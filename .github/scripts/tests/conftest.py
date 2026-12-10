"""Pytest setup for the shared-module tests (Finding #57).

Puts helpers/ on sys.path the same way prod scripts do via _paths, so the
pure shared modules (names, rest_edge) import without the four-folder layout
or any network/credentials. These modules have no heavy deps (names uses only
unicodedata; rest_edge is pure arithmetic), so the suite runs anywhere with
just pytest.

Run from .github/scripts/:   python -m pytest tests/ -q
"""
import os
import sys

HELPERS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "helpers")
if HELPERS not in sys.path:
    sys.path.insert(0, HELPERS)
