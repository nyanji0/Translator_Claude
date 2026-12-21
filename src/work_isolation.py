"""Main-project path adapter: user-selected input and output paths stay in place.
The isolated development copy retains its own stricter implementation.
"""
from pathlib import Path

def local_input(value):
    return str(Path(value).resolve())

def require_local(value):
    return str(Path(value).resolve())

def install():
    pass
