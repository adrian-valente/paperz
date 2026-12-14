"""Alembic refuses to run without an explicit ``PAPERZ_DATABASE_URL`` (``alembic/env.py``).

The settings default points at ``127.0.0.1:5432``, the full compose stack's database on a
maintainer's machine; a bare ``alembic upgrade head`` once migrated it by accident. These tests run
alembic in **offline** mode (``--sql``), which never opens a connection, so even a regression of
the guard cannot touch any database from here.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run_alembic_offline(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("value", [None, "", "   "])
def test_alembic_refuses_to_run_without_an_explicit_database_url(value: str | None) -> None:
    env = {key: val for key, val in os.environ.items() if key != "PAPERZ_DATABASE_URL"}
    if value is not None:
        env["PAPERZ_DATABASE_URL"] = value
    result = _run_alembic_offline(env)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "PAPERZ_DATABASE_URL is not set" in output
    # nothing was migrated: the guard stops before any SQL is produced
    assert "CREATE TABLE" not in output and "alembic_version" not in result.stdout
