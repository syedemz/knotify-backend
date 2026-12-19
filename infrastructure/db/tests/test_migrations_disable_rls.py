"""
Static check: every table the migrations create ends up with RLS disabled.

Supabase auto-enables row level security on each new public-schema table
(see migrations 0019 and 0030). knotify authorises every table except
`users` with GRANTs, so a table left with RLS on and no policies refuses all
app_user writes. Local Postgres does not auto-enable RLS, so the integration
tests cannot catch a missing DISABLE; this test reads the migration files.

No database needed:
    python -m pytest infrastructure/db/tests/test_migrations_disable_rls.py -v
"""

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"

# Tables that intentionally keep RLS (with policies), and the internal
# _schema_init marker from 0000 (app_user never touches it).
RLS_BY_DESIGN = {"users", "_schema_init"}

CREATE_TABLE = re.compile(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:public\.)?(\w+)", re.IGNORECASE)
DISABLE_RLS = re.compile(r"\bALTER\s+TABLE\s+(?:public\.)?(\w+)\s+DISABLE\s+ROW\s+LEVEL\s+SECURITY", re.IGNORECASE)
DROP_TABLE = re.compile(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:public\.)?(\w+)", re.IGNORECASE)


def _strip_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def _forward_migrations() -> list[Path]:
    return sorted(p for p in MIGRATIONS.glob("*.sql") if not p.name.endswith(".rollback.sql"))


def test_every_created_table_has_rls_disabled():
    created: dict[str, str] = {}
    disabled: set[str] = set()
    for path in _forward_migrations():
        sql = _strip_comments(path.read_text(encoding="utf-8"))
        for name in CREATE_TABLE.findall(sql):
            created[name.lower()] = path.name
        for name in DROP_TABLE.findall(sql):
            created.pop(name.lower(), None)
        disabled.update(name.lower() for name in DISABLE_RLS.findall(sql))

    missing = {
        table: migration
        for table, migration in created.items()
        if table not in RLS_BY_DESIGN and table not in disabled
    }
    assert not missing, (
        "Tables created without `ALTER TABLE <t> DISABLE ROW LEVEL SECURITY` "
        f"(Supabase would fail-close them for app_user): {missing}"
    )
