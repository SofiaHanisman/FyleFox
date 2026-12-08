import os
import tempfile
import unittest
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from app.controllers.auth_controller import get_current_user
from app.core.config import get_settings
from app.core.database import _conninfo, get_connection
from app.main import app
from app.schemas.auth import User
from app.schemas.business import CheckSettings, DocumentFields, DocumentLine
from app.services.business_service import count_corrections, sample_documents
from app.services.document_extraction import MockDocumentExtractor
from app.services.object_storage import LocalObjectStorage, get_object_storage
from app.services.plan_service import PLANS, PlanNotAllowed, PlanService
from app.services.supplier_checks import run_checks

MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "003_add_business_workspace.sql"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _sample_rows() -> list[dict]:
    rows = []
    for index, fields in enumerate(sample_documents(date(2026, 12, 8))):
        row = fields.model_dump()
        row.update(id=uuid4(), uploaded_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=index))
        rows.append(row)
    return rows


class SupplierCheckTests(unittest.TestCase):
    def findings_by_reference(self, rows, settings=None):
        references = {row["id"]: row["reference"] for row in rows}
        found = defaultdict(set)
        for finding in run_checks(rows, settings or CheckSettings()):
            found[references[finding.document_id]].add(finding.check_code)
        return found

    def test_sample_documents_raise_one_flag_per_planted_problem(self):
        found = self.findings_by_reference(_sample_rows())
        self.assertEqual(dict(found), {
            "INV-2041": {"delivery_shortfall"},
            "ST-1126": {"statement_missing_invoice"},
            "INV-7730": {"possible_duplicate"},
            "INV-0912": {"credit_note_on_file"},
            "INV-5590": {"price_over"},
            "INV-3310": {"missing_po", "total_arithmetic"},
        })

    def test_explanations_give_the_figures(self):
        rows = _sample_rows()
        findings = {f.check_code: f for f in run_checks(rows, CheckSettings())}
        self.assertIn("show 90 of 'Treated timber 47x100 3.6m' received, but 100 are invoiced", findings["delivery_shortfall"].explanation)
        self.assertEqual(findings["delivery_shortfall"].amount_pence, 4500)
        self.assertIn("Pay £576.00 rather than £720.00", findings["credit_note_on_file"].explanation)
        self.assertEqual(findings["price_over"].amount_pence, 8000)

    def test_settings_switch_checks_off_and_set_tolerance(self):
        rows = _sample_rows()
        quiet = CheckSettings(check_duplicates=False, check_purchase_orders=False, check_deliveries=False,
                              check_credit_notes=False, check_statements=False, check_arithmetic=False)
        self.assertEqual(dict(self.findings_by_reference(rows, quiet)), {})
        tolerant = self.findings_by_reference(rows, CheckSettings(price_tolerance_percent=15))
        self.assertNotIn("price_over", tolerant.get("INV-5590", set()))
        signed = self.findings_by_reference(rows, CheckSettings(approval_threshold_pence=100000))
        self.assertIn("approval_needed", signed["INV-5521"])

    def test_exact_duplicate_number_and_missing_fields(self):
        rows = _sample_rows()
        copy = dict(next(row for row in rows if row["reference"] == "INV-5521"), id=uuid4(),
                    uploaded_at=datetime(2026, 12, 5, tzinfo=UTC), supplier_name="Harbour Electrical Ltd")
        blank = dict(DocumentFields(doc_type="invoice").model_dump(), id=uuid4(), uploaded_at=datetime.now(UTC))
        found = run_checks([*rows, copy, blank], CheckSettings())
        codes = {(f.document_id, f.check_code) for f in found}
        self.assertIn((copy["id"], "duplicate"), codes)
        self.assertIn((blank["id"], "missing_fields"), codes)


class ReviewAndExtractionTests(unittest.TestCase):
    def test_count_corrections_ignores_number_formatting(self):
        fields = DocumentFields(doc_type="invoice", supplier_name="A", total_pence=100,
                                lines=[DocumentLine(description="x", quantity=2, unit_price_pence=50, total_pence=100)])
        extracted = fields.model_dump(mode="json")
        same = fields.model_copy(update={"lines": [DocumentLine(description="x", quantity="2.000", unit_price_pence=50,
                                                                 total_pence=100)]})
        self.assertEqual(count_corrections(extracted, same), 0)
        changed = fields.model_copy(update={"supplier_name": "B", "total_pence": 120, "lines": []})
        self.assertEqual(count_corrections(extracted, changed), 3)

    def test_photos_need_manual_entry(self):
        result = MockDocumentExtractor().extract("po-118.png", "image/png", PNG)
        self.assertEqual(result.doc_type, "purchase_order")
        self.assertEqual(result.fields, {})
        self.assertGreater(result.cost_pence, 0)

    def test_storage_rejects_unsafe_keys(self):
        with tempfile.TemporaryDirectory() as root:
            storage = LocalObjectStorage(Path(root))
            key = storage.put(b"data")
            self.assertEqual(storage.get(key), b"data")
            with self.assertRaises(ValueError):
                storage.get("../../etc/passwd")


class BusinessPlanTests(unittest.TestCase):
    def user(self, account_type="business"):
        return User(id=uuid4(), email="a@example.com", account_type=account_type, created_at=datetime.now(UTC))

    def test_business_tiers(self):
        self.assertEqual([PLANS[p].entitlements.documents_per_month for p in ("starter", "growth", "business")],
                         [150, 500, 1500])
        self.assertFalse(PLANS["starter"].entitlements.configurable_checks)
        self.assertTrue(PLANS["growth"].entitlements.integrations)
        self.assertTrue(PLANS["business"].entitlements.admin_controls)
        self.assertFalse(PLANS["landlord_pro"].entitlements.supplier_checks)

    def test_annual_billing_charges_ten_months(self):
        repository = Mock()
        repository.pilot.return_value = None
        repository.active.return_value = None
        PlanService(repository).select(self.user(), "growth", "yearly")
        repository.create.assert_called_once()
        self.assertEqual(repository.create.call_args.args[2:], (89000, "yearly", 365))
        with self.assertRaises(PlanNotAllowed):
            PlanService(repository).select(self.user("landlord"), "landlord", "yearly")

    def test_pilot_pricing(self):
        repository = Mock()
        repository.active.return_value = None
        now = datetime.now(UTC)
        repository.pilot.return_value = {"pilot_ends_at": now + timedelta(days=1), "discount_ends_at": now + timedelta(days=300)}
        PlanService(repository).select(self.user(), "starter")
        self.assertEqual(repository.create.call_args.args[2], 0)
        repository.pilot.return_value = {"pilot_ends_at": now - timedelta(days=1), "discount_ends_at": now + timedelta(days=300)}
        PlanService(repository).select(self.user(), "starter")
        self.assertEqual(repository.create.call_args.args[2], 1950)

    def test_trial_is_once_and_business_only(self):
        repository = Mock()
        repository.had_business_plan.return_value = False
        with self.assertRaises(PlanNotAllowed):
            PlanService(repository).start_trial(self.user("homeowner"))
        repository.active.return_value = {"plan": "growth", "status": "trialing", "ends_at": None}
        self.assertEqual(PlanService(repository).start_trial(self.user()).status, "trialing")
        repository.had_business_plan.return_value = True
        with self.assertRaises(PlanNotAllowed):
            PlanService(repository).start_trial(self.user())


@unittest.skipUnless(os.environ.get("DDI_TEST_DATABASE") == "1", "Set DDI_TEST_DATABASE=1 for rollback-only DB tests")
class BusinessWorkspaceEndpointTests(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(_conninfo(), row_factory=psycopg.rows.dict_row)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        # Applied inside the test transaction, so it is rolled back with everything else.
        self.conn.execute(MIGRATION.read_text(encoding="utf-8"))
        self.owner = self.make_user("business")
        self.user = self.owner
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        app.dependency_overrides[get_connection] = lambda: self.conn
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={"prototype_full_access": False})
        app.dependency_overrides[get_object_storage] = lambda: LocalObjectStorage(Path(self.storage.name))
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.client.close()

    def make_user(self, account_type):
        email = f"biz-test-{uuid4()}@example.com"
        row = self.conn.execute(
            "INSERT INTO users (email, full_name, account_type, password_hash) VALUES (%s, %s, %s, 'x') RETURNING id",
            (email, f"Test {account_type}", account_type)).fetchone()
        return User(id=row["id"], email=email, account_type=account_type, created_at=datetime.now(UTC))

    def ok(self, response, code=200):
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def test_plan_gates_trial_and_document_workflow(self):
        self.assertEqual(self.client.get("/api/business/dashboard").status_code, 403)
        trial = self.ok(self.client.post("/api/plans/trial"))
        self.assertEqual((trial["plan"], trial["status"]), ("growth", "trialing"))
        self.assertEqual(self.client.post("/api/plans/trial").status_code, 400)

        upload = self.client.post("/api/business/documents", files=[("files", ("scan.png", PNG, "image/png"))])
        self.assertEqual(upload.status_code, 409, upload.text)
        self.ok(self.client.post("/api/business/data-processing/accept"))
        bad = self.client.post("/api/business/documents", files=[("files", ("x.png", b"<html>", "image/png"))])
        self.assertEqual(bad.status_code, 422)
        [document] = self.ok(self.client.post("/api/business/documents", files=[
            ("files", ("scan.png", PNG, "image/png"))], data={"doc_type": "invoice"}), 201)
        self.assertEqual((document["status"], document["hasFile"]), ("needs_review", True))
        self.assertEqual(self.client.get(f"/api/business/documents/{document['id']}/file").content, PNG)
        missing = self.ok(self.client.get(f"/api/business/exceptions?document_id={document['id']}"))
        self.assertEqual([e["checkCode"] for e in missing], ["missing_fields"])

        reviewed = self.ok(self.client.put(f"/api/business/documents/{document['id']}", json={
            "docType": "invoice", "supplierName": "Pennine Stationery", "reference": "INV-1", "relatedReference": None,
            "issueDate": date.today().isoformat(), "totalPence": 1200, "lines": []}))
        self.assertEqual((reviewed["status"], reviewed["correctionsCount"]), ("confirmed", 4))
        usage = self.ok(self.client.get("/api/business/usage"))
        self.assertEqual((usage["trial"], usage["documentsUsed"], usage["allowance"]), (True, 1, 50))

        self.ok(self.client.post("/api/business/documents/samples"), 201)
        dashboard = self.ok(self.client.get("/api/business/dashboard"))
        self.assertGreaterEqual(dashboard["openExceptions"], 7)
        self.assertIsNotNone(dashboard["recurringMismatches"])
        search = self.ok(self.client.get("/api/business/documents?q=northside&doc_type=invoice"))
        self.assertEqual([d["reference"] for d in search], ["INV-2041"])
        self.assertEqual(self.ok(self.client.get("/api/business/documents?q=%25"))[:1], [])

        flag = next(e for e in self.ok(self.client.get("/api/business/exceptions?status=open"))
                    if e["checkCode"] == "possible_duplicate")
        decided = self.ok(self.client.put(f"/api/business/exceptions/{flag['id']}",
                                          json={"status": "queried", "note": "Asked supplier", "helpful": True}))
        self.assertEqual((decided["status"], decided["helpful"]), ("queried", True))
        metrics = self.ok(self.client.get("/api/business/metrics"))
        self.assertEqual((metrics["alertsRated"], metrics["usefulAlertRate"]), (1, 1.0))
        self.assertIn("Asked supplier", self.client.get("/api/business/reports/exceptions.csv").text)
        self.assertEqual(self.client.get("/api/business/reports/suppliers.csv").status_code, 403)

        self.ok(self.client.post("/api/business/integrations/xero"))
        synced = self.ok(self.client.post("/api/business/integrations/xero/sync"))
        # INV-5521, INV-7729 and CN-044 are checked with nothing open or queried.
        self.assertEqual(synced["exported"], 3)

    def test_settings_roles_and_workspace_scoping(self):
        self.ok(self.client.put("/api/plans/me", json={"plan": "starter"}))
        self.ok(self.client.post("/api/business/documents/samples"), 201)
        self.assertEqual(self.client.put("/api/business/settings", json={"checkDuplicates": False}).status_code, 403)
        self.assertEqual(self.ok(self.client.put("/api/business/settings", json={"retentionMonths": 6}))["retentionMonths"], 6)
        self.assertEqual(self.client.put("/api/business/settings", json={"retentionMonths": 24}).status_code, 422)
        self.assertEqual(self.client.post("/api/business/members", json={"email": "v@example.com", "role": "viewer"}).status_code, 403)
        self.assertEqual(self.client.get("/api/business/integrations").status_code, 403)

        reviewer = self.make_user("landlord")
        self.ok(self.client.post("/api/business/members", json={"email": reviewer.email.upper()}), 201)
        self.ok(self.client.put("/api/plans/me", json={"plan": "business", "billingPeriod": "yearly"}))
        self.assertEqual(self.ok(self.client.put("/api/business/settings", json={"checkDuplicates": False}))["checkDuplicates"], False)

        self.user = reviewer
        [space] = self.ok(self.client.get("/api/business/workspaces"))
        self.assertEqual((space["ownerId"], space["role"]), (str(self.owner.id), "reviewer"))
        self.assertTrue(self.ok(self.client.get("/api/business/documents")))
        self.assertEqual(self.client.put("/api/business/settings", json={}).status_code, 403)
        self.assertEqual(self.client.get("/api/business/audit-log").status_code, 403)

        stranger = self.make_user("business")
        self.user = stranger
        self.assertEqual(self.client.get("/api/business/documents", headers={"X-Workspace-Id": str(self.owner.id)}).status_code, 404)
        self.user = self.make_user("homeowner")
        self.assertEqual(self.client.get("/api/business/documents").status_code, 403)

        self.user = self.owner
        events = [event["action"] for event in self.ok(self.client.get("/api/business/audit-log"))]
        self.assertIn("member_invited", events)

    def test_partner_referral_and_pilot(self):
        accountant = self.make_user("business")
        self.user = accountant
        partner = self.ok(self.client.post("/api/business/partner", json={"firmName": "Ledger & Co"}), 201)
        self.user = self.owner
        self.assertEqual(self.client.post("/api/business/referral", json={"code": "FOX-NOPE"}).status_code, 404)
        self.ok(self.client.post("/api/business/referral", json={"code": partner["code"].lower()}), 201)
        self.assertEqual(self.client.post("/api/business/referral", json={"code": partner["code"]}).status_code, 409)
        self.ok(self.client.put("/api/plans/me", json={"plan": "growth"}))
        self.user = accountant
        partner = self.ok(self.client.get("/api/business/partner"))
        self.assertEqual((partner["monthlyCommissionPence"], partner["clients"][0]["plan"]), (1780, "growth"))

        self.conn.execute("DELETE FROM pilot_participants")
        self.user = self.owner
        pilot = self.ok(self.client.post("/api/business/pilot"))
        self.assertEqual((pilot["enrolled"], pilot["currentPricing"], pilot["placesLeft"]), (True, "free", 4))
        self.assertEqual(self.ok(self.client.put("/api/plans/me", json={"plan": "business"}))["pricePence"], 0)


if __name__ == "__main__":
    unittest.main()
