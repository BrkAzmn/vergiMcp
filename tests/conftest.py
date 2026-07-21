from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest) -> Iterator[Path]:
    """Python 3.14'teki Windows 0o700 ACL davranisindan etkilenmeyen test klasoru."""

    root = (Path.cwd() / ".test-work").resolve()
    root.mkdir(mode=0o777, exist_ok=True)
    path = root / f"{request.node.name[:40]}-{uuid4().hex}"
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        resolved = path.resolve()
        if resolved.parent == root:
            shutil.rmtree(resolved, ignore_errors=True)
