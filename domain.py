import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from datetime import datetime, timezone

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError

from database import WorkshopRepository, execute

log = logging.getLogger("workshop")
ROUNDS = 600_000


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handle: str = Field(min_length=3, max_length=40, pattern=r"^[a-zA-Z0-9_]+$")
    password: str = Field(min_length=10, max_length=128)


class Workshop(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=90)
    starts_at: AwareDatetime
    capacity: StrictInt = Field(ge=1, le=60)

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("starts_at", mode="before")
    @classmethod
    def require_iso(cls, value):
        if isinstance(value, datetime):
            return value
        if not isinstance(value, str) or len(value) < 11 or value[10] not in "Tt":
            raise ValueError("Ожидается дата со временем и часовым поясом")
        return value


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ROUNDS).hex()


def new_id():
    return uuid.uuid4().hex


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def public_workshop(row):
    return {**row, "starts_at": datetime.fromtimestamp(row["starts_at"], timezone.utc).isoformat(),
            "free": row["capacity"] - row["booked"]}


class Studio:
    def __init__(self, db, cache=None, repo=None, clock=time.time):
        self.db = db
        self.cache = cache
        self.repo = repo or WorkshopRepository()
        self.clock = clock

    def register(self, data):
        uid, salt = new_id(), secrets.token_bytes(16)
        handle = data.handle.lower()
        digest = salt.hex() + ":" + password_hash(data.password, salt)
        try:
            with self.db.transaction(write=True) as c:
                execute(c, "INSERT INTO members VALUES (:id,:handle,:digest)", id=uid, handle=handle, digest=digest)
        except IntegrityError as exc:
            raise Problem(409, "Этот логин занят") from exc
        return {"id": uid, "handle": handle}

    def login(self, data):
        with self.db.transaction() as c:
            row = execute(c, "SELECT id, secret FROM members WHERE handle=:h", h=data.handle.lower()).mappings().first()
        salt, known = row["secret"].split(":") if row else ("0" * 32, "0" * 64)
        matches = hmac.compare_digest(password_hash(data.password, bytes.fromhex(salt)), known)
        if not row or not matches:
            raise Problem(401, "Проверьте логин и пароль")
        token = secrets.token_urlsafe(32)
        with self.db.transaction(write=True) as c:
            execute(c, "INSERT INTO sessions VALUES (:t,:u,:e)", t=token_hash(token),
                    u=row["id"], e=int(self.clock())+86400)
        return {"token": token, "expires_in": 86400}

    def member(self, token):
        with self.db.transaction() as c:
            row = execute(c, """SELECT m.id, m.handle FROM members m JOIN sessions s ON m.id=s.member_id
                WHERE s.digest=:token AND s.expires_at>:now""", token=token_hash(token),
                          now=int(self.clock())).mappings().first()
        if not row:
            raise Problem(401, "Нужна действующая сессия")
        return dict(row)

    def logout(self, token):
        with self.db.transaction(write=True) as c:
            execute(c, "DELETE FROM sessions WHERE digest=:t", t=token_hash(token))

    def catalog(self, page=1, size=20, *, lookahead=False):
        with self.db.transaction() as c:
            revision = execute(c, "SELECT revision FROM catalog_version WHERE id=1").scalar_one()
            key = f"studio:catalog:{revision}:{page}:{size}"
            if lookahead:
                key += ":next"
            if self.cache is not None:
                try:
                    value = self.cache.get(key)
                    if value is not None:
                        return json.loads(value)
                except (RedisError, ValueError):
                    log.warning("cache read failed", exc_info=True)
            result = [public_workshop(row) for row in self.repo.list(c, (page-1)*size, size + int(lookahead))]
        if self.cache is not None:
            try:
                self.cache.set(key, json.dumps(result), ex=60)
            except RedisError:
                log.warning("cache write failed", exc_info=True)
        return result

    def get(self, wid):
        with self.db.transaction() as c:
            row = self.repo.get(c, wid)
        if not row:
            raise Problem(404, "Занятие не найдено")
        return public_workshop(row)

    def save(self, uid, data, wid=None):
        start = int(data.starts_at.timestamp())
        if start <= int(self.clock()):
            raise Problem(422, "Занятие должно начинаться в будущем")
        with self.db.transaction(write=True) as c:
            if wid is None:
                wid = new_id()
                execute(c, """INSERT INTO workshops(id,host_id,title,starts_at,capacity)
                    VALUES(:id,:uid,:title,:start,:capacity)""",
                        id=wid, uid=uid, title=data.title, start=start, capacity=data.capacity)
            else:
                self._owned(c, uid, wid)
                result = execute(c, """UPDATE workshops SET title=:title,starts_at=:start,capacity=:cap
                    WHERE id=:id AND booked<=:cap""", id=wid, title=data.title, start=start, cap=data.capacity)
                if not result.rowcount:
                    raise Problem(409, "Вместимость меньше числа записей")
            self.repo.bump(c)
            return public_workshop(self.repo.get(c, wid))

    def _owned(self, c, uid, wid):
        lock = "" if self.db.sqlite else " FOR UPDATE"
        host = execute(c, "SELECT host_id FROM workshops WHERE id=:id" + lock, id=wid).scalar()
        if not host:
            raise Problem(404, "Занятие не найдено")
        if host != uid:
            raise Problem(403, "Требуются права организатора этого занятия")

    def delete(self, uid, wid):
        with self.db.transaction(write=True) as c:
            self._owned(c, uid, wid)
            if not execute(c, "DELETE FROM workshops WHERE id=:id AND booked=0", id=wid).rowcount:
                raise Problem(409, "Сначала отмените записи")
            self.repo.bump(c)

    def reserve(self, uid, wid):
        with self.db.transaction(write=True) as c:
            if not execute(c, """UPDATE workshops SET booked=booked+1
                WHERE id=:id AND booked<capacity AND starts_at>:now""", id=wid, now=int(self.clock())).rowcount:
                if not self.repo.get(c, wid):
                    raise Problem(404, "Занятие не найдено")
                raise Problem(409, "Запись закрыта или места закончились")
            bid = new_id()
            try:
                execute(c, "INSERT INTO bookings VALUES (:id,:u,:w)", id=bid, u=uid, w=wid)
            except IntegrityError as exc:
                raise Problem(409, "Вы уже записаны") from exc
            title = self.repo.get(c, wid)["title"]
            execute(c, "INSERT INTO outbox(id,member_id,message) VALUES (:id,:u,:msg)",
                    id=bid, u=uid, msg=f"Запись подтверждена · {title}")
            self.repo.bump(c)
            return {"id": bid, "workshop_id": wid}

    def cancel(self, uid, wid):
        with self.db.transaction(write=True) as c:
            lock = "" if self.db.sqlite else " FOR UPDATE"
            execute(c, "SELECT id FROM workshops WHERE id=:id" + lock, id=wid).first()
            if not execute(c, "DELETE FROM bookings WHERE member_id=:u AND workshop_id=:w", u=uid,w=wid).rowcount:
                raise Problem(404, "Активная запись не найдена")
            execute(c, "UPDATE workshops SET booked=booked-1 WHERE id=:w", w=wid)
            self.repo.bump(c)

    def mine(self, uid):
        with self.db.transaction() as c:
            rows = execute(c, """SELECT b.id,b.workshop_id,w.title FROM bookings b
                JOIN workshops w ON w.id=b.workshop_id WHERE b.member_id=:u ORDER BY w.starts_at,w.id""", u=uid)
            notices = execute(c, "SELECT event_id,message FROM notifications WHERE member_id=:u ORDER BY event_id", u=uid)
            return {"bookings": [dict(r) for r in rows.mappings()], "notifications": [dict(r) for r in notices.mappings()]}
