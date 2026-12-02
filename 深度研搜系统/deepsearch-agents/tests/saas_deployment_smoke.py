"""Local Docker rehearsal only; creates synthetic accounts, restarts API/worker.

Run explicitly from repository root. No real provider calls or existing keys.
"""
import secrets
import subprocess
import time
import httpx

COMPOSE = ["docker", "compose", "--env-file", "saas-test-data/compose.env", "-f", "docker/compose.saas.yaml"]
BASE = "http://127.0.0.1:8080"


def docker(*args):
    subprocess.run([*COMPOSE, *args], check=True, capture_output=True, timeout=60)


def register(client, prefix):
    response = client.post("/api/auth/register", json={"email": prefix + "@example.com", "password": secrets.token_urlsafe(20), "space_name": "合成部署演练空间"})
    assert response.status_code == 201, response.status_code
    client.headers["X-CSRF-Token"] = response.json()["csrf"]
    space = client.get("/api/me").json()["spaces"][0]["id"]
    client.headers["X-Space-ID"] = space
    return space


def wait_for(operation, predicate):
    for _ in range(45):
        try:
            response = operation()
            if predicate(response):
                return response
        except (httpx.TransportError, ValueError):
            pass
        time.sleep(1)
    raise AssertionError("Deployment operation did not recover within 45 seconds")


def main():
    stamp = secrets.token_hex(6)
    with httpx.Client(base_url=BASE, headers={"Origin": BASE}, timeout=30) as a, httpx.Client(base_url=BASE, headers={"Origin": BASE}, timeout=30) as b:
        assert a.get("/api/health").json()["mode"] == "demo", "Only run against isolated demo mode"
        register(a, "rehearsal-a-" + stamp)
        register(b, "rehearsal-b-" + stamp)
        docker("stop", "worker")
        try:
            body = {"query": "部署演练：比较产品协作功能", "public_brief": "产品协作功能", "sources": ["web"], "public_confirmed": True, "budget": 40}
            response = a.post("/api/tasks", json=body, headers={"Idempotency-Key": "rehearsal-" + stamp})
            assert response.status_code == 201, response.status_code
            task_id = response.json()["id"]
            assert a.get(f"/api/tasks/{task_id}").json()["state"] == "queued"
            docker("restart", "api")
            wait_for(lambda: a.get("/api/me"), lambda r: r.status_code == 200)
            assert a.get(f"/api/tasks/{task_id}").json()["state"] == "queued"
            assert b.get(f"/api/tasks/{task_id}").status_code == 404
        finally:
            docker("start", "worker")
        wait_for(lambda: a.get(f"/api/tasks/{task_id}"), lambda r: r.status_code == 200 and r.json()["state"] == "partial")
        rid = a.get("/api/reports").json()[0]["id"]
        assert b.get(f"/api/reports/{rid}").status_code == 404
        assert b.get(f"/api/reports/{rid}/export").status_code == 404
        usage = a.get("/api/usage").json()
        assert usage["available"] == 994 and usage["reserved"] == 0
        assert a.get(f"/api/tasks/{task_id}/events?after=1").json()["events"][0]["seq"] == 2
        print("PASS: PostgreSQL-backed queue/session persistence across API restart, worker restart, cross-tenant denial, settlement, event replay.")


if __name__ == "__main__":
    main()
