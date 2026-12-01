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

    def add_member(self, c, identifier, handle, digest):
        execute(c, "INSERT INTO members VALUES (:id,:handle,:digest)", id=identifier, handle=handle, digest=digest)

    def credentials(self, c, handle):
        return execute(c, "SELECT id, secret FROM members WHERE handle=:h", h=handle).mappings().first()

    def add_session(self, c, digest, member_id, expires_at):
        execute(c, "INSERT INTO sessions VALUES (:t,:u,:e)", t=digest, u=member_id, e=expires_at)

    def session_member(self, c, token, now):
        return execute(c, """SELECT m.id, m.handle FROM members m JOIN sessions s ON m.id=s.member_id
                WHERE s.digest=:token AND s.expires_at>:now""", token=token, now=now).mappings().first()

    def revoke_session(self, c, digest):
        execute(c, "DELETE FROM sessions WHERE digest=:t", t=digest)

    def revision(self, c):
        return execute(c, "SELECT revision FROM catalog_version WHERE id=1").scalar_one()

    def insert_workshop(self, c, identifier, host_id, title, start, capacity):
        execute(c, """INSERT INTO workshops(id,host_id,title,starts_at,capacity)
                    VALUES(:id,:uid,:title,:start,:capacity)""", id=identifier, uid=host_id, title=title, start=start, capacity=capacity)

    def change_workshop(self, c, identifier, title, start, capacity):
        return execute(c, """UPDATE workshops SET title=:title,starts_at=:start,capacity=:cap
                    WHERE id=:id AND booked<=:cap""", id=identifier, title=title, start=start, cap=capacity).rowcount

    def locked_owner(self, c, identifier):
        lock = "" if c.dialect.name == "sqlite" else " FOR UPDATE"
        return execute(c, "SELECT host_id FROM workshops WHERE id=:id" + lock, id=identifier).scalar()

    def delete_empty(self, c, identifier):
        return execute(c, "DELETE FROM workshops WHERE id=:id AND booked=0", id=identifier).rowcount

    def take_seat(self, c, identifier, now):
        return execute(c, """UPDATE workshops SET booked=booked+1
                WHERE id=:id AND booked<capacity AND starts_at>:now""", id=identifier, now=now).rowcount

    def insert_booking(self, c, identifier, member_id, workshop_id):
        execute(c, "INSERT INTO bookings VALUES (:id,:u,:w)", id=identifier, u=member_id, w=workshop_id)

    def enqueue_confirmation(self, c, identifier, member_id, message):
        execute(c, "INSERT INTO outbox(id,member_id,message) VALUES (:id,:u,:msg)", id=identifier, u=member_id, msg=message)

    def lock_workshop(self, c, identifier):
        lock = "" if c.dialect.name == "sqlite" else " FOR UPDATE"
        return execute(c, "SELECT id FROM workshops WHERE id=:id" + lock, id=identifier).first()

    def delete_booking(self, c, member_id, workshop_id):
        return execute(c, "DELETE FROM bookings WHERE member_id=:u AND workshop_id=:w", u=member_id, w=workshop_id).rowcount

    def release_seat(self, c, workshop_id):
        execute(c, "UPDATE workshops SET booked=booked-1 WHERE id=:w", w=workshop_id)

    def bookings_for(self, c, member_id):
        return execute(c, """SELECT b.id,b.workshop_id,w.title FROM bookings b
                JOIN workshops w ON w.id=b.workshop_id WHERE b.member_id=:u ORDER BY w.starts_at,w.id""", u=member_id).mappings().all()

    def notices_for(self, c, member_id):
        return execute(c, "SELECT event_id,message FROM notifications WHERE member_id=:u ORDER BY event_id", u=member_id).mappings().all()
