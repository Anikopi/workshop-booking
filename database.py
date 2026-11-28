from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent


class Database:
    def __init__(self, url):
        self.sqlite = make_url(url).get_backend_name() == "sqlite"
        self.engine = create_engine(url, pool_pre_ping=True)
        if self.sqlite:
            @event.listens_for(self.engine, "connect")
            def configure(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA busy_timeout=10000")

    @contextmanager
    def transaction(self, write=False):
        with self.engine.begin() as connection:
            if self.sqlite and write:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            yield connection

    def migrate(self):
        with self.transaction(write=True) as connection:
            if not self.sqlite:
                connection.execute(text("SELECT pg_advisory_xact_lock(7140051)"))
            connection.execute(text("CREATE TABLE IF NOT EXISTS migrations (name VARCHAR(100) PRIMARY KEY)"))
            for path in sorted(ROOT.glob("[0-9][0-9][0-9]_*.sql")):
                if execute(connection, "SELECT name FROM migrations WHERE name=:name", name=path.name).first():
                    continue
                for statement in path.read_text(encoding="utf-8").split(";"):
                    if statement.strip():
                        connection.exec_driver_sql(statement.strip())
                execute(connection, "INSERT INTO migrations (name) VALUES (:name)", name=path.name)


def execute(connection, sql, **params):
    return connection.execute(text(sql), params)


class WorkshopRepository:
    CATALOG = """
        SELECT w.id, w.title, w.starts_at, w.capacity, w.booked, m.handle AS host
        FROM workshops w JOIN members m ON m.id=w.host_id
    """

    def list(self, connection, offset, size):
        rows = execute(connection, self.CATALOG + " ORDER BY w.starts_at, w.id LIMIT :n OFFSET :off",
                       n=size, off=offset)
        return [dict(row) for row in rows.mappings()]

    def get(self, connection, wid):
        row = execute(connection, self.CATALOG + " WHERE w.id=:id", id=wid).mappings().first()
        return dict(row) if row else None

    def bump(self, connection):
        execute(connection, "UPDATE catalog_version SET revision=revision+1 WHERE id=1")
