"""План запроса на воспроизводимом наборе из 5000 занятий."""
import sqlite3
from pathlib import Path

from database import ROOT


def run():
    with sqlite3.connect(":memory:") as db:
        db.executescript((ROOT/"001_schema.sql").read_text(encoding="utf-8"))
        db.execute("INSERT INTO members VALUES ('host','workshop','demo')")
        db.executemany("INSERT INTO workshops VALUES (?, 'host', 'Print', ?, 6, 0)",
                       ((str(i), 2_000_000_000 + i * 60) for i in range(5000)))
        query = """SELECT w.id,w.title,m.handle FROM workshops w JOIN members m ON m.id=w.host_id
            WHERE w.starts_at >= ? ORDER BY w.starts_at,w.id LIMIT 20"""
        def plan():
            for row in db.execute("EXPLAIN QUERY PLAN " + query, (2_000_100_000,)):
                print(row[3])
        print("Without schedule index:")
        plan()
        db.executescript((ROOT/"002_indexes.sql").read_text(encoding="utf-8"))
        print("With schedule index:")
        plan()
        assert len(db.execute(query,(2_000_100_000,)).fetchall()) == 20


if __name__ == "__main__":
    run()
