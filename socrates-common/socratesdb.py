"""The Socrates database: one SQLite file shared by the extractor and (later) the web app.

It holds the market catalogue, the data-source symbol mapping, and the arrays and reversals the
extractor collects. The schema is built and updated by the numbered .sql files in migrations/,
applied in order; the file's number is stored in PRAGMA user_version so each one runs once.
"""

import re
import sqlite3
from pathlib import Path

DB_NAME = "socrates.sqlite"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def connect(path, migrations_dir=MIGRATIONS_DIR):
    """Open (creating when missing) the Socrates database and bring its schema up to date"""
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode = WAL")   # the app can read while the extractor writes
    db.execute("PRAGMA foreign_keys = ON")
    apply_migrations(db, migrations_dir)
    return db


def apply_migrations(db, migrations_dir=MIGRATIONS_DIR):
    """Run every migration newer than PRAGMA user_version, each in its own transaction.
    Returns the names of the files applied."""
    migrations_dir = Path(migrations_dir)
    current = db.execute("PRAGMA user_version").fetchone()[0]
    applied = []
    for path in sorted(migrations_dir.glob("*.sql")):
        match = re.match(r"(\d+)", path.name)
        if not match:
            continue
        number = int(match.group(1))
        if number <= current:
            continue
        sql = path.read_text(encoding="utf-8")
        # A real transaction, so a migration that fails partway leaves nothing behind. executescript
        # would commit first and break that, so the statements are run one by one instead.
        try:
            db.execute("BEGIN")
            for statement in split_statements(sql):
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {number}")
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        applied.append(path.name)
    return applied


def split_statements(sql):
    """Split a migration file into statements on semicolons, skipping -- line comments and
    semicolons inside single-quoted strings (market names may contain punctuation)."""
    statements, buf, in_string, comment = [], [], False, False
    for ch in sql:
        if comment:
            if ch == "\n":
                comment = False
                buf.append(ch)
            continue
        if ch == "'":
            in_string = not in_string
            buf.append(ch)
        elif not in_string and ch == "-" and buf and buf[-1] == "-":
            buf.pop()          # drop the first dash of a -- comment
            comment = True
        elif ch == ";" and not in_string:
            statement = "".join(buf).strip()
            if statement:
                statements.append(statement)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements
