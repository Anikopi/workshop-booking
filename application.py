import json
import logging
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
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


async def body(request, model):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise Problem(415, "Передайте JSON")
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > 16384:
        raise Problem(413, "Тело запроса слишком велико")
    raw = await request.body()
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


def bearer(request):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 128:
        raise Problem(401, "Требуется токен сессии")
    return token


def number(request, key, default, maximum):
    try:
        value = int(request.query_params.get(key, default))
        if 1 <= value <= maximum:
            return value
    except ValueError:
        pass
    raise Problem(422, f"Параметр {key} вне допустимого диапазона")


def reply(value, status=200, location=None):
    headers = {"Location": location} if location else None
    return JSONResponse(value, status_code=status, headers=headers)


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
    allowed = set(origins if origins is not None else filter(None, os.getenv("CORS_ORIGINS", "").split(",")))

    app = FastAPI(title="Афиша мастерской", version="1.0.0",
                  docs_url="/docs", openapi_url="/assets/openapi.json")
    app.openapi = lambda: json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))

    def formatted(request, status, message):
        rid = getattr(request.state, "rid", "")
        return JSONResponse({"error": {"status": status, "message": message, "request_id": rid}},
                            status_code=status)

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return formatted(request, exc.status, str(exc))

    @app.middleware("http")
    async def trace(request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if re.fullmatch(r"[\w-]{1,64}", incoming, flags=re.ASCII) else uuid.uuid4().hex
        request.state.rid = rid
        start = time.monotonic()
        origin = request.headers.get("origin")
        if request.method == "OPTIONS" and request.url.path.startswith("/api/"):
            if origin in allowed:
                response = Response(status_code=204)
            else:
                response = formatted(request, 403, "Источник не разрешён")
        else:
            try:
                response = await call_next(request)
            except Exception:
                log.exception("handler error request_id=%s", rid)
                response = formatted(request, 500, "Внутренняя ошибка")
            if response.status_code in (404, 405):
                raw = b""
                async for chunk in response.body_iterator:
                    raw += chunk
                try:
                    ours = isinstance(json.loads(raw), dict) and b'"error"' in raw
                except ValueError:
                    ours = False
                if ours:
                    response = Response(raw, status_code=response.status_code,
                                        headers=dict(response.headers), media_type="application/json")
                elif response.status_code == 405:
                    response = formatted(request, 405, "Метод недоступен")
                else:
                    response = formatted(request, 404, "Маршрут не найден")
        if request.url.path != "/metrics":
            method = request.method if request.method in {"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"} else "OTHER"
            calls.labels(method, str(response.status_code)).inc()
            latency.observe(time.monotonic() - start)
        log.info("request_id=%s method=%s path=%s status=%s ms=%.2f", rid, request.method,
                 request.url.path, response.status_code, 1000 * (time.monotonic() - start))
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Vary"] = "Origin"
        if origin in allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, X-Request-ID"
            response.headers["Access-Control-Expose-Headers"] = "X-Request-ID, Location, Link"
        return response

    @app.get("/")
    async def home():
        return FileResponse(str(ROOT / "index.html"))

    @app.get("/assets/{name}")
    async def asset(name: str):
        if name not in ASSETS:
            raise Problem(404, "Файл не найден")
        return FileResponse(str(ROOT / name), media_type=ASSETS[name])

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/api/health")
    async def health():
        with db.transaction() as c:
            execute(c, "SELECT 1").scalar_one()
        return reply({"status": "ok"})

    @app.post("/api/members")
    async def register(request: Request):
        return reply(studio.register(await body(request, Account)), 201)

    @app.post("/api/sessions")
    async def login(request: Request):
        return reply(studio.login(await body(request, Account)), 201)

    @app.delete("/api/sessions/current")
    async def logout(request: Request):
        token = bearer(request)
        studio.member(token)
        studio.logout(token)
        return Response(status_code=204)

    @app.get("/api/me")
    async def profile(request: Request):
        member = studio.member(bearer(request))
        return reply({**member, **studio.mine(member["id"])})

    @app.get("/api/workshops")
    async def catalog(request: Request):
        page = number(request, "page", 1, 10000)
        size = number(request, "size", 20, 100)
        items = studio.catalog(page, size, lookahead=True)
        headers = {}
        if len(items) > size and page < 10000:
            headers["Link"] = f'</api/workshops?page={page+1}&size={size}>; rel="next"'
        return JSONResponse(items[:size], headers=headers)

    @app.post("/api/workshops")
    async def create(request: Request):
        item = studio.save(studio.member(bearer(request))["id"], await body(request, Workshop))
        return reply(item, 201, "/api/workshops/" + item["id"])

    @app.get("/api/workshops/{wid}")
    async def detail(wid: str):
        return reply(studio.get(wid))

    @app.put("/api/workshops/{wid}")
    async def update(wid: str, request: Request):
        return reply(studio.save(studio.member(bearer(request))["id"], await body(request, Workshop), wid))

    @app.delete("/api/workshops/{wid}")
    async def remove(wid: str, request: Request):
        studio.delete(studio.member(bearer(request))["id"], wid)
        return Response(status_code=204)

    @app.post("/api/workshops/{wid}/bookings")
    async def reserve(wid: str, request: Request):
        return reply(studio.reserve(studio.member(bearer(request))["id"], wid), 201)

    @app.delete("/api/workshops/{wid}/bookings/me")
    async def cancel(wid: str, request: Request):
        studio.cancel(studio.member(bearer(request))["id"], wid)
        return Response(status_code=204)

    return app


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run(create_app(), host="127.0.0.1", port=8000)
