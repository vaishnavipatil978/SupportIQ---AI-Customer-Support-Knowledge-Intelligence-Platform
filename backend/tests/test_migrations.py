"""Migration tests: the schema must match the models, and migrations must reverse cleanly."""

import pytest

from tests.conftest import NO_VECTOR_REVISION, _alembic

pytestmark = pytest.mark.db


def test_models_match_migrations(migrated_database: str, requires_vector: None) -> None:
    result = _alembic(migrated_database, "check")

    assert result.returncode == 0, result.stderr
    assert "No new upgrade operations detected" in (result.stdout + result.stderr)


def test_migration_downgrades_and_upgrades_again(migrated_database: str, vector_available: bool) -> None:
    target = "head" if vector_available else NO_VECTOR_REVISION

    down = _alembic(migrated_database, "downgrade", "base")
    assert down.returncode == 0, down.stderr

    up = _alembic(migrated_database, "upgrade", target)
    assert up.returncode == 0, up.stderr
