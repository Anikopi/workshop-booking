import logging
import os
import time

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from database import Database, execute

QUEUE = "studio:confirmations"


def publish_due(db, queue, now):
    """SQL хранит задания до подтверждения. Потеря элемента Redis компенсируется повторной публикацией."""
    with db.transaction(write=True) as c:
        suffix = "" if db.sqlite else " FOR UPDATE SKIP LOCKED"
        ids = list(execute(c, """SELECT id FROM outbox WHERE done=0 AND retry_after<=:now
            ORDER BY retry_after,id LIMIT 50""" + suffix, now=now).scalars())
        for event_id in ids:
            execute(c, "UPDATE outbox SET retry_after=:ts WHERE id=:id", ts=now+15, id=event_id)
    if ids:
        queue.rpush(QUEUE, *ids)
    return len(ids)


def deliver(db, event_id):
    with db.transaction(write=True) as c:
        claimed = execute(c, "UPDATE outbox SET done=1 WHERE id=:id AND done=0", id=event_id)
        if not claimed.rowcount:
            return False
        execute(c, """INSERT INTO notifications(event_id,member_id,message)
            SELECT id,member_id,message FROM outbox WHERE id=:id""", id=event_id)
    return True


def run():
    logging.basicConfig(level=logging.INFO)
    db = Database(os.environ.get("DATABASE_URL", "sqlite:///workshops.db"))
    db.migrate()
    queue = Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
                           decode_responses=True, socket_timeout=5)
    while True:
        try:
            publish_due(db, queue, int(time.time()))
            item = queue.blpop(QUEUE, timeout=2)
            if item and deliver(db, item[1]):
                logging.info("confirmation delivered event=%s", item[1])
        except (RedisError, SQLAlchemyError):
            logging.exception("worker retry")
            time.sleep(2)


if __name__ == "__main__":
    run()
