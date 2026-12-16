"""Alembic setup checks that need no database (M3.3): run in the default offline suite."""

import configparser
import io
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from agenttrace.db import models as m
from agenttrace.db.config import ENV_VARS

ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = ROOT / "alembic.ini"
HEAD = "7751e3481bb0"


def test_alembic_ini_holds_no_database_url_or_credentials() -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(ALEMBIC_INI, encoding="utf-8")
    assert "sqlalchemy.url" not in parser["alembic"]
    raw = ALEMBIC_INI.read_text(encoding="utf-8")
    assert "postgresql://" not in raw and "postgresql+psycopg://" not in raw


def test_single_linear_history_with_the_initial_revision_as_head() -> None:
    script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
    assert script.get_heads() == [HEAD]
    revisions = list(script.walk_revisions())
    assert [r.revision for r in revisions] == [HEAD]
    assert revisions[0].down_revision is None


def test_offline_sql_renders_the_whole_schema_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`alembic upgrade head --sql` needs only the dialect: no environment, no connection."""
    for var in ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)
    buffer = io.StringIO()
    config = Config(str(ALEMBIC_INI), output_buffer=buffer)
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head", sql=True)
    sql = buffer.getvalue()
    created = set(re.findall(r"CREATE TABLE (\w+)", sql))
    assert created == set(m.Base.metadata.tables) | {"alembic_version"}
    assert sql.count("DEFERRABLE INITIALLY DEFERRED") == 2
    assert "BIGSERIAL" in sql  # trials.id is assigned by the database
    assert "planned_trials % trials_per_case = 0" in sql  # one `%`, not autogenerate's `%%`
    assert "%%" not in sql


def test_every_orm_constraint_name_appears_in_the_migration() -> None:
    (path,) = (ROOT / "src" / "agenttrace" / "db" / "migrations" / "versions").glob("*.py")
    source = path.read_text(encoding="utf-8")
    names = {c.name for t in m.Base.metadata.tables.values() for c in t.constraints}
    names |= {i.name for t in m.Base.metadata.tables.values() for i in t.indexes}
    missing = sorted(str(n) for n in names if f'"{n}"' not in source)
    assert missing == []


def test_the_migration_environment_imports_nothing_from_shopdesk() -> None:
    migrations = ROOT / "src" / "agenttrace" / "db" / "migrations"
    for path in migrations.rglob("*.py"):
        assert "shopdesk" not in path.read_text(encoding="utf-8"), path
