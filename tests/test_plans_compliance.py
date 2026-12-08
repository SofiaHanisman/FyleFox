import os
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.controllers.auth_controller import get_current_user
from app.core.config import get_settings
from app.core.database import _conninfo, get_connection
from app.main import app
from app.schemas.auth import User
from app.schemas.compliance import CertificateCreate
from app.services.compliance_service import _spreadsheet_safe
from app.services.plan_service import PLANS, PlanNotAllowed, PlanRequired, PlanService


class PlanDefinitionTests(unittest.TestCase):
    def test_entitlements_widen_with_each_landlord_plan(self):
        self.assertEqual(PLANS["landlord"].entitlements.max_properties, 10)
        self.assertIsNone(PLANS["landlord_pro"].entitlements.max_properties)
        self.assertFalse(PLANS["landlord"].entitlements.compliance_hub)
        self.assertTrue(PLANS["landlord_pro"].entitlements.compliance_hub)
        self.assertTrue(PLANS["landlord_pro"].entitlements.invoice_check)
        self.assertFalse(PLANS["free"].entitlements.invoice_check)

    def test_homeowner_cannot_select_landlord_plan(self):
        service = PlanService(Mock())
        user = User(id=uuid4(), email="a@example.com", account_type="homeowner", created_at=datetime.now(UTC))
        with self.assertRaises(PlanNotAllowed):
            service.select(user, "landlord_pro")

    def test_require_rejects_missing_feature(self):
        repository = Mock()
        repository.active.return_value = {"plan": "landlord", "ends_at": None}
        with self.assertRaises(PlanRequired):
            PlanService(repository).require(uuid4(), "compliance_hub")

    def test_prototype_default_plan_by_account_type(self):
        repository = Mock()
        repository.active.return_value = None
        for account_type, expected in (("homeowner", "project_pass"), ("landlord", "landlord_pro")):
            repository.account_type.return_value = account_type
            self.assertEqual(PlanService(repository, prototype_full_access=True).current(uuid4()).plan, expected)
            self.assertEqual(PlanService(repository, prototype_full_access=False).current(uuid4()).plan, "free")

    def test_prototype_default_does_not_override_subscription(self):
        repository = Mock()
        repository.active.return_value = {"plan": "quote_check", "ends_at": None}
        repository.account_type.return_value = "homeowner"
        self.assertEqual(PlanService(repository, prototype_full_access=True).current(uuid4()).plan, "quote_check")

    def test_certificate_validation(self):
        base = {"propertyId": str(uuid4()), "certType": "gas_safety"}
        with self.assertRaises(ValidationError):
            CertificateCreate.model_validate({**base, "issuedOn": "2026-02-01", "expiresOn": "2026-01-01"})
        with self.assertRaises(ValidationError):
            CertificateCreate.model_validate({**base, "epcRating": "C"})

    def test_csv_cells_cannot_start_formulas(self):
        self.assertEqual(_spreadsheet_safe("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(_spreadsheet_safe("Boiler"), "Boiler")


@unittest.skipUnless(os.environ.get("DDI_TEST_DATABASE") == "1", "Set DDI_TEST_DATABASE=1 for rollback-only DB tests")
class PlanAndComplianceEndpointTests(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(_conninfo(), row_factory=psycopg.rows.dict_row)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        owner = self.conn.execute(
            "INSERT INTO users (email, account_type, password_hash) VALUES (%s, 'landlord', 'test-login-disabled') RETURNING id",
            (f"plan-test-{uuid4()}@example.com",),
        ).fetchone()
        self.user = User(id=owner["id"], email="test@example.com", account_type="landlord", created_at=datetime.now(UTC))
        app.dependency_overrides[get_connection] = lambda: self.conn
        app.dependency_overrides[get_current_user] = lambda: self.user
        # These tests check real plan limits, so prototype full access is switched off.
        app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={"prototype_full_access": False})
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.client.close()

    def choose(self, plan):
        response = self.client.put("/api/plans/me", json={"plan": plan})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_plan_selection_and_property_limit(self):
        self.assertEqual(self.client.get("/api/plans/me").json()["plan"], "free")
        self.assertEqual(self.client.post("/api/landlord/properties", json={"addressLine1": "One"}).status_code, 201)
        blocked = self.client.post("/api/landlord/properties", json={"addressLine1": "Two"})
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(self.choose("landlord")["entitlements"]["maxProperties"], 10)
        self.assertEqual(self.client.post("/api/landlord/properties", json={"addressLine1": "Two"}).status_code, 201)
        self.assertEqual(self.client.put("/api/plans/me", json={"plan": "project_pass"}).status_code, 400)
        self.assertEqual(self.choose("free")["plan"], "free")

    def test_pro_workflows_are_gated_and_owner_scoped(self):
        property_id = self.client.post("/api/landlord/properties", json={"addressLine1": "Rental"}).json()["properties"][0]["id"]
        self.assertEqual(self.client.get("/api/landlord/certificates").status_code, 403)
        self.choose("landlord")
        today = date.today()
        certificate = self.client.post("/api/landlord/certificates", json={
            "propertyId": property_id, "certType": "gas_safety", "expiresOn": (today + timedelta(days=10)).isoformat()})
        self.assertEqual(certificate.status_code, 201, certificate.text)
        self.assertEqual(certificate.json()[0]["status"], "due_soon")
        self.assertEqual(self.client.get("/api/landlord/repair-reports").status_code, 403)
        self.assertEqual(self.client.get("/api/landlord/expenses.csv").status_code, 200)

        self.choose("landlord_pro")
        report = self.client.post("/api/landlord/repair-reports", json={
            "propertyId": property_id, "category": "leak", "description": "Kitchen leak", "urgency": "urgent"})
        self.assertEqual(report.status_code, 201, report.text)
        report_id = report.json()[0]["id"]
        closed = self.client.post(f"/api/landlord/repair-reports/{report_id}/status", json={"status": "closed", "note": "Fixed"})
        self.assertEqual(closed.json()[0]["status"], "closed")
        self.assertEqual([event["status"] for event in closed.json()[0]["events"]], ["reported", "closed"])
        self.assertEqual(self.client.get("/api/landlord/trader-scorecards").status_code, 200)

        job = self.client.post("/api/projects", json={"propertyId": property_id, "title": "Leak fix", "location": "x",
            "traderName": "Plumber", "quoteScope": "Fix", "acceptedQuotePence": 5000}).json()
        self.client.post(f"/api/projects/{job['id']}/payments", json={"amountPence": 5000, "kind": "final", "paidOn": today.isoformat()})
        categorised = self.client.put(f"/api/landlord/expenses/jobs/{job['id']}", json={"taxCategory": "repairs_maintenance"})
        self.assertEqual(categorised.status_code, 200, categorised.text)
        self.assertEqual(categorised.json()["confirmedByCategory"], {"repairs_maintenance": 5000})
        scorecard = self.client.get("/api/landlord/trader-scorecards").json()[0]
        self.assertEqual((scorecard["name"], scorecard["acceptedPence"], scorecard["paidPence"]), ("Plumber", 5000, 5000))

        self.user = self.user.model_copy(update={"id": uuid4()})
        self.conn.execute("INSERT INTO users (id, email, account_type, password_hash) VALUES (%s, %s, 'landlord', 'x')",
                          (self.user.id, f"other-{uuid4()}@example.com"))
        self.conn.execute("INSERT INTO subscriptions (user_id, plan) VALUES (%s, 'landlord_pro')", (self.user.id,))
        self.assertEqual(self.client.post(f"/api/landlord/repair-reports/{report_id}/status", json={"status": "repair"}).status_code, 404)
        self.assertEqual(self.client.put(f"/api/landlord/expenses/jobs/{job['id']}", json={"taxCategory": "other"}).status_code, 404)
        self.assertEqual(self.client.post("/api/landlord/certificates", json={"propertyId": property_id, "certType": "eicr"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
