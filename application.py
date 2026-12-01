import json
import logging
import os
import re
import time
import uuid

from bottle import Bottle, HTTPResponse, request, response, static_file
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from pydantic import ValidationError
from redis import Redis

from database import Database, ROOT, execute
from domain import Account, Problem, Studio, Workshop

log = logging.getLogger("workshop.http")
ASSETS = {
    "studio.css": "text/css",
    "studio.js": "text/javascript",
    "openapi.json": "application/json",
    "print.webp": "image/webp",
}


def body(model):
    if request.content_type.split(";")[0] != "application/json":
        raise Problem(415, "Передайте JSON")
    if request.content_length > 16384:
        raise Problem(413, "Тело запроса слишком велико")
    raw = request.body.read(16385)
    if len(raw) > 16384:
        raise Problem(413, "Тело запроса слишком велико")
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise Problem(400, "Некорректный JSON") from None
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) or "body" for error in exc.errors())
        raise Problem(422, "Проверьте поля: " + fields) from None


def bearer():
    scheme, _, token = request.get_header("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 128:
        raise Problem(401, "Требуется токен сессии")
    return token


def number(key, default, maximum):
    try:
        value = int(request.query.get(key, default))
        if 1 <= value <= maximum:
            return value
    except ValueError:
        pass
    raise Problem(422, f"Параметр {key} вне допустимого диапазона")


def reply(value, status=200, location=None):
    response.status = status
    if location:
        response.set_header("Location", location)
    response.content_type = "application/json; charset=utf-8"
    return json.dumps(value, ensure_ascii=False)


def create_app(db=None, cache=None, origins=None):
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(levelname)s %(name)s %(message)s")
    if db is None:
        db = Database(os.getenv("DATABASE_URL", "sqlite:///workshops.db"))
        if os.getenv("REDIS_URL"):
            cache = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True,
                                   socket_timeout=2, socket_connect_timeout=2)
    db.migrate()
    studio = Studio(db, cache)
    registry = CollectorRegistry()
    calls = Counter("studio_http_requests", "Completed HTTP requests", ["method", "status"], registry=registry)
    latency = Histogram("studio_http_duration_seconds", "HTTP response time", registry=registry)
    app = Bottle()
    app.config["catchall"] = False
    allowed = set(origins if origins is not None else filter(None, os.getenv("CORS_ORIGINS", "").split(",")))

    @app.hook("before_request")
    def before():
        incoming = request.get_header("X-Request-ID", "")
        rid = incoming if re.fullmatch(r"[\w-]{1,64}", incoming, flags=re.ASCII) else uuid.uuid4().hex
        request.environ["studio.rid"] = rid
        request.environ["studio.start"] = time.monotonic()

    @app.hook("after_request")
    def after():
        rid = request.environ["studio.rid"]
        if request.path != "/metrics":
            method = request.method if request.method in {"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"} else "OTHER"
            calls.labels(method, str(response.status_code)).inc()
            latency.observe(time.monotonic() - request.environ["studio.start"])
        log.info("request_id=%s method=%s path=%s status=%s ms=%.2f", rid, request.method,
                 request.path, response.status_code, 1000 * (time.monotonic() - request.environ["studio.start"]))
        response.set_header("X-Request-ID", rid)
        response.set_header("X-Content-Type-Options", "nosniff")
        response.set_header("Vary", "Origin")
        origin = request.get_header("Origin")
        if origin in allowed:
            response.set_header("Access-Control-Allow-Origin", origin)
            response.set_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            response.set_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Request-ID")
            response.set_header("Access-Control-Expose-Headers", "X-Request-ID, Location, Link")

    def formatted(status, message):
        rid = request.environ["studio.rid"]
        return reply({"error": {"status": status, "message": message, "request_id": rid}}, status)

    def guarded(callback):
        def endpoint(*args, **kwargs):
            try:
                return callback(*args, **kwargs)
            except Problem as exc:
                return formatted(exc.status, str(exc))
            except HTTPResponse:
                raise
            except Exception:
                log.exception("handler error request_id=%s", request.environ["studio.rid"])
                return formatted(500, "Внутренняя ошибка")
        return endpoint

    app.install(guarded)

    @app.error(404)
    @app.error(405)
    def missing(err):
        return formatted(err.status_code, "Маршрут не найден" if err.status_code == 404 else "Метод недоступен")

    def preflight(**params):
        if request.get_header("Origin") not in allowed:
            raise Problem(403, "Источник не разрешён")
        response.status = 204

    @app.get("/")
    def home():
        return static_file("index.html", root=str(ROOT))

    @app.get("/docs")
    def docs():
        return static_file("docs.html", root=str(ROOT))

    @app.get("/assets/<name>")
    def asset(name):
        if name not in ASSETS:
            raise Problem(404, "Файл не найден")
        return static_file(name, root=str(ROOT), mimetype=ASSETS[name])

    @app.get("/metrics")
    def metrics():
        response.content_type = CONTENT_TYPE_LATEST
        return generate_latest(registry)

    @app.get("/api/health")
    def health():
        with db.transaction() as c:
            execute(c, "SELECT 1").scalar_one()
        return reply({"status": "ok"})

    @app.post("/api/members")
    def register():
        return reply(studio.register(body(Account)), 201)

    @app.post("/api/sessions")
    def login():
        return reply(studio.login(body(Account)), 201)

    @app.delete("/api/sessions/current")
    def logout():
        token = bearer()
        studio.member(token)
        studio.logout(token)
        response.status = 204

    @app.get("/api/me")
    def profile():
        member = studio.member(bearer())
        return reply({**member, **studio.mine(member["id"])})

    @app.get("/api/workshops")
    def catalog():
        page = number("page", 1, 10000)
        size = number("size", 20, 100)
        items = studio.catalog(page, size, lookahead=True)
        if len(items) > size and page < 10000:
            response.set_header("Link", f'</api/workshops?page={page+1}&size={size}>; rel="next"')
        return reply(items[:size])

    @app.post("/api/workshops")
    def create():
        item = studio.save(studio.member(bearer())["id"], body(Workshop))
        return reply(item, 201, "/api/workshops/"+item["id"])

    @app.get("/api/workshops/<wid>")
    def detail(wid):
        return reply(studio.get(wid))

    @app.put("/api/workshops/<wid>")
    def update(wid):
        return reply(studio.save(studio.member(bearer())["id"], body(Workshop), wid))

    @app.delete("/api/workshops/<wid>")
    def remove(wid):
        studio.delete(studio.member(bearer())["id"], wid)
        response.status = 204

    @app.post("/api/workshops/<wid>/bookings")
    def reserve(wid):
        return reply(studio.reserve(studio.member(bearer())["id"], wid), 201)

    @app.delete("/api/workshops/<wid>/bookings/me")
    def cancel(wid):
        studio.cancel(studio.member(bearer())["id"], wid)
        response.status = 204

    for rule in sorted({route.rule for route in app.routes if route.rule.startswith("/api/")}):
        app.route(rule, method="OPTIONS", callback=preflight)
    return app


if __name__ == "__main__":
    from wsgiref.simple_server import make_server

    logging.basicConfig(level=logging.INFO)
    with make_server("127.0.0.1", 8000, create_app()) as server:
        print("http://127.0.0.1:8000", flush=True)
        server.serve_forever()
