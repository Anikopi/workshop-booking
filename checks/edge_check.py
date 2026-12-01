import json
import ssl
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from pathlib import Path


def fetch(url, data=None):
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, context=ssl._create_unverified_context(), timeout=6)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.headers, json.load(response)


base = "https://localhost:8443"
code, headers, body = fetch(base + "/api/members", b" " * 16385)
assert code == 413 and body["error"]["request_id"] == headers["X-Request-ID"]
code, headers, body = fetch(base + "/api/no-such-route")
rid = headers["X-Request-ID"]
assert code == 404 and rid == body["error"]["request_id"]
logs = subprocess.check_output(["docker", "compose", "logs", "--no-color", "api", "api2"], text=True)
line = next(line for line in logs.splitlines() if rid in line and "status=404" in line)
Path("evidence/trace.txt").write_text(f"GET /api/no-such-route\nHTTP {code}\nX-Request-ID: {rid}\n" +
                                      json.dumps(body, ensure_ascii=False) + "\n" + line + "\n")
seen = set()
for _ in range(6):
    code, headers, _ = fetch(base + "/api/health")
    assert code == 200
    seen.add(headers["X-Request-ID"])
logs = subprocess.check_output(["docker", "compose", "logs", "--no-color", "api", "api2"], text=True)
assert all(any(line.startswith(service) and any(r in line for r in seen) for line in logs.splitlines())
           for service in ("api-1", "api2-1")), logs
for attempt in range(20):
    try:
        _, _, data = fetch("http://localhost:9090/api/v1/query?query=up%7Bjob%3D%22studio%22%7D")
        result = data["data"]["result"]
        if len(result) == 2 and all(r["value"][1] == "1" for r in result):
            break
    except (OSError, URLError):
        pass
    time.sleep(2)
else:
    raise RuntimeError("Prometheus did not reach both instances")
print(Path("evidence/trace.txt").read_text())
print("HTTPS, JSON 413, both upstreams and two live Prometheus targets verified.")
