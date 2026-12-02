"""Deterministic workflow/security tests. No real providers or secrets required."""
from dataclasses import replace
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.saas.api import create_app
from app.saas.config import Settings
from app.saas.manage import adjust, purge, reconcile
from app.saas.models import Event, Evidence, Ledger, Report, Step, Task, Tenant
from app.saas.providers import ProviderFailure, Providers, UnknownConsumption
from app.saas.service import now
from app.saas.worker import Worker


class SaaSTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.settings = Settings(database_url="sqlite:///" + str(root / "test.db"), data_dir=root)
        self.app = create_app(self.settings)
        self.app.state.db.create()
        self.db = self.app.state.db
        self.clients = []
        self.a, self.sa = self.register("admin-a@example.com", "空间甲")
        self.b, self.sb = self.register("admin-b@example.com", "空间乙")

    def tearDown(self):
        for client in self.clients:
            client.close()
        self.db.engine.dispose()
        self.temp.cleanup()

    def client(self):
        c = TestClient(self.app)
        c.headers["Origin"] = "http://testserver"
        self.clients.append(c)
        return c

    def login_headers(self, client, result):
        self.assertEqual(result.status_code, 201, result.text)
        client.headers["X-CSRF-Token"] = result.json()["csrf"]

    def register(self, address, name):
        c = self.client()
        self.login_headers(c, c.post("/api/auth/register", json={"email": address, "password": "test-password-123", "space_name": name}))
        space = c.get("/api/me").json()["spaces"][0]["id"]
        c.headers["X-Space-ID"] = space
        return c, space

    def member(self):
        invite = self.a.post("/api/invitations", json={"email": "member@example.com"})
        self.assertEqual(invite.status_code, 201)
        c = self.client()
        token = invite.json()["token"]
        self.login_headers(c, c.post("/api/invitations/join", json={"token": token, "password": "member-password-123"}))
        c.headers["X-Space-ID"] = self.sa
        return c, token

    def create(self, client=None, key="request-0001", **overrides):
        payload = {"query": "对比产品的协作功能与用量管理", "public_brief": "协作产品 功能对比", "sources": ["web"], "budget": 40, "public_confirmed": True}
        payload.update(overrides)
        response = (client or self.a).post("/api/tasks", headers={"Idempotency-Key": key}, json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def run_task(self):
        Worker(self.db, self.settings).once()

    def report(self, client=None):
        rows = (client or self.a).get("/api/reports").json()
        self.assertEqual(len(rows), 1, rows)
        return rows[0]["id"]

    def test_auth_csrf_and_server_owned_tenant(self):
        self.assertEqual(self.client().get("/api/tasks").status_code, 401)
        self.a.headers["X-Space-ID"] = self.sb
        self.assertEqual(self.a.get("/api/tasks").status_code, 404)
        self.a.headers["X-Space-ID"] = self.sa
        self.assertEqual(self.a.post("/api/policy", json={"model_allowed": True}).status_code, 405)
        self.a.headers["X-CSRF-Token"] = "wrong"
        self.assertEqual(self.a.post("/api/invitations", json={"email": "x@example.com"}).status_code, 403)
        self.a.headers["Origin"] = "https://evil.example"
        self.assertEqual(self.a.post("/api/auth/login", json={"email": "admin-a@example.com", "password": "test-password-123"}).status_code, 403)

    def test_extra_tenant_id_is_rejected(self):
        response = self.a.post("/api/tasks", headers={"Idempotency-Key": "injected-key"}, json={"query": "test research", "sources": ["kb"], "tenant_id": self.sb})
        self.assertEqual(response.status_code, 422)

    def test_private_tasks_not_visible_even_to_admin(self):
        member, _ = self.member()
        task = self.create(member)
        self.assertEqual(self.a.get(f"/api/tasks/{task['id']}").status_code, 404)
        self.assertEqual(self.a.get(f"/api/tasks/{task['id']}/events").status_code, 404)
        self.assertEqual(self.a.post(f"/api/tasks/{task['id']}/cancel").status_code, 404)
        self.assertEqual(self.a.get("/api/tasks").json(), [])

    def test_report_share_revoke_and_cross_tenant(self):
        member, _ = self.member()
        self.create(member)
        self.run_task()
        rid = self.report(member)
        self.assertEqual(self.a.get(f"/api/reports/{rid}").status_code, 404)
        self.assertEqual(member.patch(f"/api/reports/{rid}/share", json={"shared": True}).status_code, 200)
        result = self.a.get(f"/api/reports/{rid}")
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["evidence"])
        self.assertNotIn("query", result.json())
        self.assertIsNone(self.a.get("/api/reports?shared=true").json()[0]["task_id"])
        self.assertEqual(self.b.get(f"/api/reports/{rid}").status_code, 404)
        self.assertEqual(self.b.get(f"/api/reports/{rid}/export").status_code, 404)
        member.patch(f"/api/reports/{rid}/share", json={"shared": False})
        self.assertEqual(self.a.get(f"/api/reports/{rid}").status_code, 404)

    def test_member_invite_single_use_and_role(self):
        member, token = self.member()
        self.assertEqual(member.post("/api/invitations/accept", json={"token": token}).status_code, 400)
        self.assertEqual(member.post("/api/invitations", json={"email": "x@example.com"}).status_code, 403)
        self.assertEqual(member.patch("/api/policy", json={"model_allowed": True}).status_code, 403)
        self.assertEqual(member.get("/api/members").status_code, 403)

    def test_member_removed_loses_access_and_queued_task_cancelled(self):
        member, _ = self.member()
        task = self.create(member)
        row = next(m for m in self.a.get("/api/members").json() if m["role"] == "member")
        self.assertEqual(self.a.delete(f"/api/members/{row['id']}").status_code, 200)
        self.assertEqual(member.get("/api/documents").status_code, 404)
        with self.db.transaction() as session:
            t = session.get(Task, task["id"])
            self.assertEqual(t.state, "cancelled")
            self.assertTrue(t.settled)
        self.assertEqual(self.a.get("/api/usage").json()["available"], 1000)

    def test_idempotency_and_mismatch(self):
        first = self.create()
        self.assertEqual(self.create()["id"], first["id"])
        response = self.a.post("/api/tasks", headers={"Idempotency-Key": "request-0001"}, json={"query": "different query", "sources": ["kb"]})
        self.assertEqual(response.status_code, 409)
        usage = self.a.get("/api/usage").json()
        self.assertEqual((usage["available"], usage["reserved"]), (960, 40))

    def test_duplicate_concurrent_requests_reserve_once(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: self.create()["id"], range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(self.a.get("/api/usage").json()["reserved"], 40)

    def test_budget_cannot_overspend_concurrently(self):
        adjust(self.db, self.sa, -960, "reduce", "concurrency fixture")
        def request(i):
            return self.a.post("/api/tasks", headers={"Idempotency-Key": f"parallel-{i}"}, json={"query": "valid research", "sources": ["kb"], "budget": 40}).status_code
        with ThreadPoolExecutor(max_workers=3) as pool:
            statuses = list(pool.map(request, range(3)))
        self.assertEqual(statuses.count(201), 1)
        self.assertEqual(statuses.count(409), 2)
        usage = self.a.get("/api/usage").json()
        self.assertEqual((usage["available"], usage["reserved"]), (0, 40))

    def test_cancel_is_idempotent_and_releases_once(self):
        t = self.create()
        for _ in range(2):
            self.assertEqual(self.a.post(f"/api/tasks/{t['id']}/cancel").status_code, 200)
        self.run_task()
        usage = self.a.get("/api/usage").json()
        self.assertEqual((usage["available"], usage["reserved"]), (1000, 0))

    def test_success_persistent_events_and_export(self):
        t = self.create()
        self.run_task()
        result = self.a.get(f"/api/tasks/{t['id']}").json()
        self.assertEqual(result["state"], "partial")
        all_events = self.a.get(f"/api/tasks/{t['id']}/events").json()["events"]
        after = all_events[2]["seq"]
        replay = self.a.get(f"/api/tasks/{t['id']}/events?after={after}").json()["events"]
        self.assertEqual(replay, all_events[3:])
        rid = self.report()
        self.assertEqual(self.a.get(f"/api/reports/{rid}/export?format=md").status_code, 200)
        pdf = self.a.get(f"/api/reports/{rid}/export?format=pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        usage = self.a.get("/api/usage").json()
        self.assertEqual((usage["available"], usage["reserved"]), (994, 0))
        self.run_task()
        self.assertEqual(self.a.get("/api/usage").json()["available"], 994)

    def test_documents_scope_and_ingestion(self):
        member, _ = self.member()
        self.assertEqual(member.post("/api/documents", files={"file": ("x.md", b"text")}).status_code, 403)
        response = self.a.post("/api/documents", files={"file": ("team.md", "协作产品定位：团队共享研究成果，用量管理是约束。".encode())})
        self.assertEqual(response.status_code, 201, response.text)
        did = response.json()["id"]
        self.run_task()
        self.assertEqual(self.a.get("/api/documents").json()[0]["state"], "ready")
        self.assertEqual(self.b.get("/api/documents").json(), [])
        self.assertEqual(self.b.get(f"/api/documents/{did}/content").status_code, 404)
        self.assertEqual(member.get(f"/api/documents/{did}/content").status_code, 200)
        self.create(sources=["kb"], public_brief="", public_confirmed=False)
        self.run_task()
        payload = self.a.get(f"/api/reports/{self.report()}").json()
        self.assertEqual(payload["evidence"][0]["source"], "kb")
        self.assertEqual(self.a.delete(f"/api/documents/{did}").status_code, 200)
        self.assertEqual(member.get(f"/api/documents/{did}/content").status_code, 404)

    def test_unsafe_uploads_and_sensitive_search(self):
        for name, content in [("bad.exe", b"MZ"), ("bad.md", b"\x00\xff"), ("fake.pdf", b"not pdf")]:
            self.assertEqual(self.a.post("/api/documents", files={"file": (name, content)}).status_code, 422)
        self.assertEqual(self.a.post("/api/tasks", headers={"Idempotency-Key": "secret-query"}, json={"query": "valid research", "sources": ["web"], "public_brief": "内部机密项目代号", "public_confirmed": True}).status_code, 422)

    def test_no_evidence_refunds_customer_but_keeps_execution_record(self):
        t = self.create(sources=["kb"], public_brief="", public_confirmed=False)
        self.run_task()
        self.assertEqual(self.a.get(f"/api/tasks/{t['id']}").json()["state"], "failed")
        self.assertEqual(self.a.get("/api/usage").json()["available"], 1000)
        with self.db.transaction() as session:
            self.assertTrue(session.scalar(select(Step).where(Step.task_id == t["id"])))

    def test_recovery_reuses_completed_steps_and_fences_old_worker(self):
        t = self.create()
        old = Worker(self.db, self.settings)
        claim = old.claim()
        old.step(claim, "研究计划", 8, lambda task: old.providers.plan(task))
        with self.db.transaction() as session:
            session.get(Task, t["id"]).lease = now() - 1
        new = Worker(self.db, self.settings)
        new_claim = new.claim()
        new.execute(new_claim)
        old.execute(claim)
        self.assertEqual(self.a.get("/api/usage").json()["available"], 994)
        with self.db.transaction() as session:
            plans = list(session.scalars(select(Step).where(Step.task_id == t["id"], Step.name == "研究计划")))
            self.assertEqual(len(plans), 1)
            self.assertEqual(session.get(Task, t["id"]).attempts, 2)

    def test_unknown_call_retains_reservation_until_operator_resolution(self):
        class Uncertain(Providers):
            def web(self, _):
                raise UnknownConsumption("simulated transport timeout")
        t = self.create()
        Worker(self.db, self.settings, Uncertain(self.settings)).once()
        result = self.a.get(f"/api/tasks/{t['id']}").json()
        self.assertEqual(result["state"], "reconciling")
        self.assertEqual(self.a.get("/api/usage").json()["reserved"], 40)
        self.run_task()
        reconcile(self.db, t["id"], 0, "fixture provider confirmed failure")
        reconcile(self.db, t["id"], 0, "duplicate resolution")
        self.assertEqual(self.a.get("/api/usage").json()["available"], 1000)

    def test_crashed_live_call_is_reconciled_even_when_cancellation_was_requested(self):
        t = self.create()
        with self.db.transaction() as session:
            task = session.get(Task, t["id"])
            task.state, task.lease, task.cancel = "running", now() - 1, True
            session.add(Step(tenant_id=self.sa, task_id=task.id, name="网页证据", state="started", credits=0))
        worker = Worker(self.db, replace(self.settings, mode="live"))
        worker.once()
        self.assertEqual(self.a.get(f"/api/tasks/{t['id']}").json()["state"], "reconciling")
        self.assertEqual(self.a.get("/api/usage").json()["reserved"], 40)

    def test_invalid_report_preserves_provider_usage_but_refunds_user(self):
        class InvalidReport(Providers):
            def report(self, *_):
                raise ProviderFailure("引用不符合契约", {"total_tokens": 1001, "input_tokens": 900, "output_tokens": 101})
        t = self.create()
        Worker(self.db, self.settings, InvalidReport(self.settings)).once()
        self.assertEqual(self.a.get("/api/usage").json()["available"], 1000)
        with self.db.transaction() as session:
            step = session.scalar(select(Step).where(Step.task_id == t["id"], Step.name == "汇总与引用校验"))
            self.assertEqual(step.state, "failed")
            self.assertEqual(step.credits, 2)
            self.assertIn("1001", step.metrics)

    def test_cancel_during_external_call_records_charge_without_delivering(self):
        parent = self
        class CancelDuringCall(Providers):
            def web(self, brief):
                parent.a.post(f"/api/tasks/{t['id']}/cancel")
                return super().web(brief)
        t = self.create()
        Worker(self.db, self.settings, CancelDuringCall(self.settings)).once()
        result = self.a.get(f"/api/tasks/{t['id']}").json()
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(result["consumed"], 4)
        self.assertEqual(self.a.get("/api/reports").json(), [])
        self.assertEqual(self.a.get("/api/usage").json()["available"], 996)

    def test_usage_has_no_private_query_and_operator_adjust_is_idempotent(self):
        self.create()
        body = self.a.get("/api/usage").text
        self.assertNotIn("对比产品", body)
        adjust(self.db, self.sa, 200, "grant-1", "test allocation")
        adjust(self.db, self.sa, 200, "grant-1", "test allocation")
        self.assertEqual(self.a.get("/api/usage").json()["available"], 1160)

    def test_legacy_routes_are_not_exposed(self):
        for url in ("/api/files?path=/", "/api/download?path=/", "/api/task"):
            self.assertEqual(self.a.get(url).status_code, 404)

    def test_retention_removes_report_and_evidence(self):
        t = self.create()
        self.run_task()
        with self.db.transaction() as session:
            session.get(Task, t["id"]).finished = now() - 91 * 86400
        self.assertEqual(purge(self.db, 90), 1)
        self.assertEqual(self.a.get("/api/reports").json(), [])
        with self.db.transaction() as session:
            self.assertEqual(list(session.scalars(select(Evidence))), [])


if __name__ == "__main__":
    unittest.main()
