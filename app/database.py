import datetime as dt
import json
import pathlib

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import database_url

engine = create_engine(database_url(), connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def _json_default(o):
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    raise TypeError(f"not serializable: {type(o)}")


def dump_json(value) -> str:
    return json.dumps(value, default=_json_default, ensure_ascii=False)


def load_json(raw: str | None, default=None):
    if not raw:
        return default
    return json.loads(raw)


def init_db() -> None:
    from app import models  # noqa: F401

    # fresh hosts (Render etc.) have no var/ dir — create before SQLite touches it
    db_path = database_url().replace("sqlite:///", "")
    if db_path and not db_path.startswith(":"):
        pathlib.Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    _migrate_sqlite()


def _migrate_sqlite() -> None:
    """create_all doesn't ALTER existing tables — add missing columns by hand."""
    migrations = {
        "hr_accounts": {
            "role": "VARCHAR(32) DEFAULT 'hr'",
            "is_verified": "BOOLEAN DEFAULT 0",
            "is_blocked": "BOOLEAN DEFAULT 0",
        },
    }
    with engine.begin() as conn:
        for table, columns in migrations.items():
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            if not existing:
                continue
            for col, ddl in columns.items():
                if col not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
