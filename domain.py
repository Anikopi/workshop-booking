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

from database import WorkshopRepository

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
                self.repo.add_member(c, uid, handle, digest)
        except IntegrityError as exc:
            raise Problem(409, "Этот логин занят") from exc
        return {"id": uid, "handle": handle}

    def login(self, data):
        with self.db.transaction() as c:
            row = self.repo.credentials(c, data.handle.lower())
        salt, known = row["secret"].split(":") if row else ("0" * 32, "0" * 64)
        matches = hmac.compare_digest(password_hash(data.password, bytes.fromhex(salt)), known)
        if not row or not matches:
            raise Problem(401, "Проверьте логин и пароль")
        token = secrets.token_urlsafe(32)
        with self.db.transaction(write=True) as c:
            self.repo.add_session(c, token_hash(token), row["id"], int(self.clock())+86400)
        return {"token": token, "expires_in": 86400}

    def member(self, token):
        with self.db.transaction() as c:
            row = self.repo.session_member(c, token_hash(token), int(self.clock()))
        if not row:
            raise Problem(401, "Нужна действующая сессия")
        return dict(row)

    def logout(self, token):
        with self.db.transaction(write=True) as c:
            self.repo.revoke_session(c, token_hash(token))

    def catalog(self, page=1, size=20, *, lookahead=False):
        with self.db.transaction() as c:
            revision = self.repo.revision(c)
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
                self.repo.insert_workshop(c, wid, uid, data.title, start, data.capacity)
            else:
                self._owned(c, uid, wid)
                result = self.repo.change_workshop(c, wid, data.title, start, data.capacity)
                if not result:
                    raise Problem(409, "Вместимость меньше числа записей")
            self.repo.bump(c)
            return public_workshop(self.repo.get(c, wid))

    def _owned(self, c, uid, wid):
        host = self.repo.locked_owner(c, wid)
        if not host:
            raise Problem(404, "Занятие не найдено")
        if host != uid:
            raise Problem(403, "Требуются права организатора этого занятия")

    def delete(self, uid, wid):
        with self.db.transaction(write=True) as c:
            self._owned(c, uid, wid)
            if not self.repo.delete_empty(c, wid):
                raise Problem(409, "Сначала отмените записи")
            self.repo.bump(c)

    def reserve(self, uid, wid):
        with self.db.transaction(write=True) as c:
            if not self.repo.take_seat(c, wid, int(self.clock())):
                if not self.repo.get(c, wid):
                    raise Problem(404, "Занятие не найдено")
                raise Problem(409, "Запись закрыта или места закончились")
            bid = new_id()
            try:
                self.repo.insert_booking(c, bid, uid, wid)
            except IntegrityError as exc:
                raise Problem(409, "Вы уже записаны") from exc
            title = self.repo.get(c, wid)["title"]
            self.repo.enqueue_confirmation(c, bid, uid, f"Запись подтверждена · {title}")
            self.repo.bump(c)
            return {"id": bid, "workshop_id": wid}

    def cancel(self, uid, wid):
        with self.db.transaction(write=True) as c:
            self.repo.lock_workshop(c, wid)
            if not self.repo.delete_booking(c, uid, wid):
                raise Problem(404, "Активная запись не найдена")
            self.repo.release_seat(c, wid)
            self.repo.bump(c)

    def mine(self, uid):
        with self.db.transaction() as c:
            rows = self.repo.bookings_for(c, uid)
            notices = self.repo.notices_for(c, uid)
            return {"bookings": [dict(r) for r in rows], "notifications": [dict(r) for r in notices]}
