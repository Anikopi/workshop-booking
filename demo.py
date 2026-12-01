import json
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from application import create_app
from database import Database
from jobs import deliver, publish_due, QUEUE


class Client:
    def __init__(self, app):
        self.app = app
        self.http = TestClient(app)

    def call(self, method, path, data=None, token=None, *, headers=None, raw=None, media="application/json"):
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = "Bearer " + token
        payload = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        if payload is not None:
            headers["Content-Type"] = media
        response = self.http.request(method, path, content=payload, headers=headers)
        result_headers = {k.lower(): v for k, v in response.headers.items()}
        if response.content and "application/json" in result_headers.get("content-type", ""):
            value = response.json()
        else:
            value = response.content
        return response.status_code, value, result_headers


def future_workshop(capacity=1):
    return {"title": "Линогравюра на бумаге", "starts_at": (datetime.now(timezone.utc)+timedelta(days=7)).isoformat(),
            "capacity": capacity}


def run():
    from fakeredis import FakeRedis

    with TemporaryDirectory() as folder:
        db = Database("sqlite:///" + (Path(folder)/"demo.db").as_posix())
        queue = FakeRedis(decode_responses=True)
        api = Client(create_app(db, queue))

        def show(method, path, expected, body=None, token=None):
            status, value, headers = api.call(method, path, body, token)
            assert status == expected, (status, value)
            print(f"{method:6} {path:<55} {status}  {headers.get('x-request-id','')}")
            return value

        def account(handle):
            data = {"handle":handle,"password":secrets.token_urlsafe(16)}
            show("POST","/api/members",201,data)
            return show("POST","/api/sessions",201,data)["token"]

        try:
            host, first, second = [account(h) for h in ("host", "alina", "pavel")]
            workshop = show("POST","/api/workshops",201,future_workshop(),host)
            path = "/api/workshops/" + workshop["id"]
            show("GET","/api/workshops",200)
            show("POST",path+"/bookings",201,token=first)
            show("POST",path+"/bookings",409,token=second)
            show("DELETE",path,403,token=first)
            publish_due(db, queue, 0)
            event_id = queue.lpop(QUEUE)
            assert deliver(db, event_id) and not deliver(db, event_id)
            profile = show("GET","/api/me",200,token=first)
            print(profile["notifications"][0]["message"])
            show("DELETE",path+"/bookings/me",204,token=first)
            show("DELETE",path,204,token=host)
        finally:
            db.engine.dispose()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    run()
