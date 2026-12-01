import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from fakeredis import FakeRedis
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import ConnectionError
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from application import create_app
from database import Database, ROOT, WorkshopRepository, execute
from demo import Client, future_workshop
from domain import Problem, Studio, Workshop
from jobs import QUEUE, deliver, publish_due


@pytest.fixture
def db(tmp_path):
    pg = os.getenv("TEST_DATABASE_URL")
    if pg:
        schema = "studio_test_" + uuid.uuid4().hex
        admin = create_engine(pg)
        with admin.begin() as c:
            c.exec_driver_sql("CREATE SCHEMA " + schema)
        store = Database(make_url(pg).update_query_dict({"options": "-csearch_path="+schema}))
    else:
        store = Database("sqlite:///"+(tmp_path/"studio.db").as_posix())
    store.migrate()
    yield store
    store.engine.dispose()
    if pg:
        with admin.begin() as c:
            c.exec_driver_sql("DROP SCHEMA " + schema + " CASCADE")
        admin.dispose()


@pytest.fixture
def queue():
    url = os.getenv("TEST_REDIS_URL")
    if url:
        return Redis.from_url(url, decode_responses=True)
    return FakeRedis(decode_responses=True)


@pytest.fixture
def client(db):
    return Client(create_app(db, origins=["https://example.test"]))


def new_user(client, name):
    data = {"handle":name, "password":"test-password-123"}
    assert client.call("POST","/api/members",data)[0] == 201
    status, session, _ = client.call("POST","/api/sessions",data)
    assert status == 201
    return session["token"]


def create(client, capacity=1):
    host = new_user(client, "studio")
    status, workshop, headers = client.call("POST","/api/workshops",future_workshop(capacity),host)
    assert status == 201 and headers["location"].endswith(workshop["id"])
    return host, headers["location"]


@pytest.mark.parametrize("cap",[0,61,True,"2"])
def test_capacity_rejects_invalid_types_and_ranges(cap):
    with pytest.raises(ValidationError):
        Workshop.model_validate(future_workshop(cap))


@pytest.mark.parametrize("cap",[1,60])
def test_capacity_inclusive_bounds(cap):
    assert Workshop.model_validate(future_workshop(cap)).capacity == cap


def test_cache_hit_bypasses_catalog_query(db):
    cache, repo = Mock(), Mock(spec=WorkshopRepository)
    cache.get.return_value = "[]"
    assert Studio(db, cache, repo).catalog() == []
    repo.list.assert_not_called()


def test_cache_rebuild_and_fallback(db, client):
    q = FakeRedis(decode_responses=True)
    service = Studio(db, q)
    assert service.catalog() == []
    host, path = create(client)
    assert service.catalog()[0]["free"] == 1
    assert len(list(q.scan_iter("studio:catalog:*"))) == 2
    cache = Mock()
    cache.get.side_effect = cache.set.side_effect = ConnectionError()
    assert Studio(db, cache).catalog()[0]["id"] == path.rsplit("/",1)[1]


def test_auth_lifecycle_and_trace(client, db):
    token = new_user(client,"guest")
    assert client.call("GET","/api/me",token=token)[1]["handle"] == "guest"
    data = {"handle":"GuEsT","password":"test-password-123"}
    assert client.call("POST","/api/members",data)[0] == 409
    assert client.call("POST","/api/sessions",{**data,"password":"wrong-password"})[0] == 401
    with db.transaction() as c:
        assert execute(c,"SELECT secret FROM members").scalar_one() != data["password"]
        assert execute(c,"SELECT digest FROM sessions").scalar_one() != token
    assert client.call("DELETE","/api/sessions/current",token=token)[0] == 204
    status, error, headers = client.call("GET","/api/me",token=token, headers={"X-Request-ID":"demo-42"})
    assert status == 401 and headers["x-request-id"] == error["error"]["request_id"] == "demo-42"


def test_crud_and_ownership(client):
    host,path = create(client,2)
    other = new_user(client,"guest")
    body = future_workshop(4)
    assert client.call("PUT",path,body,other)[0] == 403
    assert client.call("DELETE",path,token=other)[0] == 403
    assert client.call("PUT",path,body,host)[1]["capacity"] == 4
    assert client.call("GET",path)[1]["host"] == "studio"
    assert client.call("DELETE",path,token=host)[0] == 204
    assert client.call("GET",path)[0] == 404


def test_reservation_rollback_and_cancel(client):
    host,path = create(client,2)
    for name in ["anna","igor"]:
        guest = new_user(client,name)
        assert client.call("POST",path+"/bookings",token=guest)[0] == 201
        assert client.call("POST",path+"/bookings",token=guest)[0] == 409
    assert client.call("GET",path)[1]["booked"] == 2
    assert client.call("DELETE",path,token=host)[0] == 409
    assert client.call("PUT",path,future_workshop(1),host)[0] == 409
    assert client.call("DELETE",path+"/bookings/me",token=host)[0] == 404
    assert client.call("DELETE",path+"/bookings/me",token=guest)[0] == 204
    assert client.call("GET",path)[1]["free"] == 1
    assert client.call("GET","/api/me",token=guest)[1]["bookings"] == []


def test_last_seat_race(client, db):
    _, path = create(client)
    tokens = [new_user(client,n) for n in ("first","second")]
    gate = Barrier(2)
    def book(token):
        gate.wait(timeout=10)
        return client.call("POST",path+"/bookings",token=token)[0]
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(book,tokens)) == [201,409]
    with db.transaction() as c:
        assert execute(c,"SELECT COUNT(*) FROM bookings").scalar_one() == 1
        assert execute(c,"SELECT COUNT(*) FROM outbox").scalar_one() == 1
        assert execute(c,"SELECT booked FROM workshops").scalar_one() == 1


def test_outbox_redelivery(client, db, queue):
    _,path = create(client)
    user = new_user(client,"anna")
    event_id = client.call("POST",path+"/bookings",token=user)[1]["id"]
    assert publish_due(db, queue, 100) == 1
    assert queue.lpop(QUEUE) == event_id
    assert publish_due(db, queue, 105) == 0
    assert publish_due(db, queue, 116) == 1
    assert deliver(db, queue.lpop(QUEUE))
    assert not deliver(db, event_id)
    assert publish_due(db, queue, 140) == 0
    assert len(client.call("GET","/api/me",token=user)[1]["notifications"]) == 1


def test_errors_and_limits(client):
    token = new_user(client,"guest")
    assert client.call("POST","/api/members",raw=b"{")[0] == 400
    assert client.call("POST","/api/members",raw=b"x"*16385)[0] == 413
    assert client.call("POST","/api/members",media="text/plain",raw=b"test")[0] == 415
    assert client.call("POST","/api/workshops",{"title":"abc"},token)[0] == 422
    past = {**future_workshop(), "starts_at":"2000-01-01T12:00:00Z"}
    assert client.call("POST","/api/workshops",past,token)[0] == 422
    assert client.call("GET","/api/workshops?page=x")[0] == 422
    assert client.call("GET","/api/workshops?size=101")[0] == 422
    assert client.call("GET","/api/missing")[1]["error"]["status"] == 404


def test_cors_and_static(client):
    path = "/api/workshops"
    assert client.call("OPTIONS",path,headers={"Origin":"https://other.test"})[0] == 403
    status, _, headers = client.call("OPTIONS",path,headers={"Origin":"https://example.test"})
    assert status == 204 and headers["access-control-allow-origin"] == "https://example.test"
    assert client.call("GET","/")[0] == 200
    status, page, _ = client.call("GET","/docs")
    assert status == 200 and b"swagger-ui" in page
    assert client.call("GET","/assets/studio.css")[0] == 200
    assert client.call("GET","/assets/openapi.json")[1]["openapi"] == "3.1.0"
    assert client.call("GET","/assets/database.py")[0] == 404


def test_migrations_repeat_and_schema(client, db):
    db.migrate()
    with db.transaction() as c:
        assert execute(c,"SELECT COUNT(*) FROM migrations").scalar_one() == 2
    spec = json.loads((ROOT/"openapi.json").read_text(encoding="utf-8"))
    routes = {(method.lower(), route.path) for route in client.app.routes
              if getattr(route, "path", "").startswith("/api/")
              for method in getattr(route, "methods", ()) if method in {"GET", "POST", "PUT", "DELETE"}}
    assert routes == {(verb,url) for url, ops in spec["paths"].items() for verb in ops if verb!="parameters"}


def test_internal_error_has_trace(client, monkeypatch, caplog):
    def unavailable(*args, **kwargs):
        raise RuntimeError("internal diagnostic only")
    monkeypatch.setattr(Studio,"catalog",unavailable)
    status, value, headers = client.call("GET","/api/workshops",headers={"X-Request-ID":"case-500"})
    assert status == 500 and headers["x-request-id"] == value["error"]["request_id"]
    assert "internal diagnostic" not in str(value) and "case-500" in caplog.text


def test_pagination_link_stops_at_last_full_page(client):
    token = new_user(client, "organizer")
    data = future_workshop()
    for i in range(4):
        assert client.call("POST", "/api/workshops", {**data, "title": f"Занятие {i}"}, token)[0] == 201
    status, first, headers = client.call("GET", "/api/workshops?page=1&size=2")
    assert status == 200 and len(first) == 2
    assert headers["link"] == '</api/workshops?page=2&size=2>; rel="next"'
    _, last, headers = client.call("GET", "/api/workshops?page=2&size=2")
    assert len(last) == 2 and "link" not in headers
    assert len({item["id"] for item in first + last}) == 4


@pytest.mark.parametrize("method,path,expected", [
    ("GET", "/api/unknown", 404),
    ("PUT", "/api/health", 405),
    ("GET", "/assets/print.webp", 200),
])
def test_trace_and_origin_on_router_and_static_responses(client, caplog, method, path, expected):
    caplog.set_level("INFO", logger="workshop.http")
    origin = "https://example.test"
    status, content, headers = client.call(method, path, headers={"Origin": origin, "X-Request-ID": "ui-check"})
    assert status == expected and headers["x-request-id"] == "ui-check"
    assert headers["access-control-allow-origin"] == origin
    assert f"request_id=ui-check method={method} path={path} status={expected}" in caplog.text
    if expected >= 400:
        assert content["error"]["request_id"] == "ui-check"
    else:
        assert headers["content-type"].split(";")[0] == "image/webp" and content[:4] == b"RIFF"


@pytest.mark.parametrize("value", ["4102444800", "2099-01-01T10:00:00", "2099-01-01"])
def test_workshop_requires_datetime_with_timezone(value):
    with pytest.raises(ValidationError):
        Workshop.model_validate({**future_workshop(), "starts_at": value})


@pytest.mark.parametrize("exists,code", [(True, 409), (False, 404)])
def test_reserve_without_available_seat(exists, code):
    db = Mock()
    db.transaction.return_value = nullcontext("connection")
    repo = Mock(spec=WorkshopRepository)
    repo.take_seat.return_value = 0
    repo.get.return_value = {"id": "ink"} if exists else None
    with pytest.raises(Problem) as failure:
        Studio(db, repo=repo, clock=lambda: 120).reserve("guest", "ink")
    assert failure.value.status == code
    repo.take_seat.assert_called_once_with("connection", "ink", 120)
    repo.insert_booking.assert_not_called()
    repo.enqueue_confirmation.assert_not_called()


def test_reserve_last_seat_without_database():
    db = Mock()
    db.transaction.return_value = nullcontext("connection")
    repo = Mock(spec=WorkshopRepository)
    repo.take_seat.return_value = 1
    repo.get.return_value = {"title": "Линогравюра"}
    booking = Studio(db, repo=repo, clock=lambda: 120).reserve("guest", "ink")
    repo.insert_booking.assert_called_once_with("connection", booking["id"], "guest", "ink")
    repo.enqueue_confirmation.assert_called_once_with("connection", booking["id"], "guest", "Запись подтверждена · Линогравюра")
    repo.bump.assert_called_once_with("connection")


def test_metrics_observe_http_requests(client):
    client.call("GET", "/api/health")
    status, payload, _ = client.call("GET", "/metrics")
    assert status == 200 and b'studio_http_requests_total{method="GET",status="200"}' in payload
    assert b"studio_http_duration_seconds_count" in payload
