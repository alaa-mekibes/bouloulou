#!/usr/bin/env python3
"""Compatibility entry point for service units using the pre-reorg bot path."""
import os
import runpy
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, "bot"))
runpy.run_path(os.path.join(BASE_DIR, "bot", "bouloulou.py"), run_name="__main__")
