"""Where the repo's data/, docs/ and tests/ live, from a source checkout or an installed package."""

from __future__ import annotations

import os
from pathlib import Path


def repo_root() -> Path:
    """The him-workbench checkout this code works against.

    1. HIM_WORKBENCH_ROOT, if set.
    2. The checkout this file sits in (src/him_workbench/paths.py), when run from source or `pip install -e`.
    3. The current folder, when installed with plain `pip install` and run from a checkout.
    """
    env = os.environ.get("HIM_WORKBENCH_ROOT")
    if env:
        return Path(env).resolve()
    source = Path(__file__).resolve().parents[2]
    if (source / "pyproject.toml").is_file():
        return source
    return Path.cwd().resolve()
