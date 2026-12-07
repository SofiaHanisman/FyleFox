import json
import os
import unittest
from datetime import UTC, date, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import psycopg
from fastapi.testclient import TestClient
from google import genai
from google.genai import types
from pydantic import ValidationError

from app.core.config import Settings
from app.core.database import _conninfo, get_connection
from app.controllers.auth_controller import get_current_user
from app.main import app
from app.schemas.auth import User
from app.schemas.project import InvoiceAnalysis, ProjectCreate
from app.services.invoice_service import InvoiceService, invoice_price_check
from app.services.project_service import ProjectNotFound, ProjectService
from app.services.landlord_service import tax_year_start
from app.services.quote_summary_service import (
    QuoteAnalysisRateLimited, QuoteAnalysisUnavailable, QuoteFileError, UploadedQuote,
)


class InvoiceServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = InvoiceService(Settings(_env_file=None, gemini_api_key="test-key"))
        self.agreement = {"accepted_quote_pence": 10000, "paid_pence": 2000,
                          "changes": [{"amount_pence": 1000}], "quote_lines": [{"description": "Work"}]}
        self.requests = []

    def review(self, analysis=None, status_code=200):
        analysis = analysis or {"is_invoice": True, "currency": "GBP", "invoice_kind": "final",
                                "total_pence": 11000, "amount_due_pence": 9000, "summary": "Review the original."}
        def handle(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(status_code, json=(
                {"candidates": [{"content": {"parts": [{"text": json.dumps(analysis)}]}, "finishReason": "STOP"}]}
                if status_code == 200 else {"error": {"message": "Unavailable", "status": "ERROR"}}
            ))
        client = genai.Client(api_key="test-key", http_options=types.HttpOptions(
            client_args={"transport": httpx.MockTransport(handle)},
        ))
        with patch("app.services.invoice_service.genai.Client", return_value=client):
            return self.service.review(UploadedQuote("invoice.pdf", "application/pdf", b"%PDF-test"), self.agreement)

    def test_sends_agreement_and_invoice_and_matches_final_balance(self):
        result = self.review()
        self.assertEqual(result.findings, [])
        parts = self.requests[0]["contents"][0]["parts"]
        self.assertIn('"paid_pence": 2000', parts[0]["text"])
        self.assertEqual(parts[1]["inlineData"]["mimeType"], "application/pdf")
        schema = self.requests[0]["generationConfig"]["responseJsonSchema"]
        self.assertNotIn('"maxItems"', json.dumps(schema))
        self.assertNotIn('"maximum"', json.dumps(schema))

    def test_deterministic_balance_mismatch(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final",
                              "amount_due_pence": 10000, "summary": "Review."})
        self.assertEqual(result.findings[-1].source, "calculation")
        self.assertIn("90.00 GBP", result.findings[-1].detail)

    def test_interim_invoice_is_not_compared_with_final_balance(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "interim",
                              "amount_due_pence": 2000, "summary": "Deposit."})
        self.assertEqual(result.findings, [])

    def test_rejects_non_invoice_and_foreign_currency(self):
        for analysis in [{"is_invoice": False, "summary": "Not an invoice."},
                         {"is_invoice": True, "currency": "USD", "summary": "Invoice."}]:
            with self.subTest(analysis=analysis), self.assertRaises(QuoteFileError):
                self.review(analysis)

    def test_missing_currency_is_not_compared(self):
        result = self.review({"is_invoice": True, "invoice_kind": "final", "amount_due_pence": 10000, "summary": "Invoice."})
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0].title, "Currency not confirmed")

    def test_ai_cannot_claim_calculation_source(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "summary": "Review.", "findings": [
            {"title": "Check", "detail": "Check scope", "evidence": "Extra", "source": "calculation"},
        ]})
        self.assertEqual(result.findings[0].source, "ai")

    def test_provider_errors(self):
        for status_code, exception in [(400, QuoteFileError), (429, QuoteAnalysisRateLimited), (500, QuoteAnalysisUnavailable)]:
            with self.subTest(status_code=status_code), self.assertRaises(exception):
                self.review(status_code=status_code)

    def test_file_limits_before_provider_call(self):
        for upload in [UploadedQuote("invoice.pdf", "application/pdf", b""),
                       UploadedQuote("invoice.pdf", "application/pdf", b"x" * (14 * 1024 * 1024 + 1)),
                       UploadedQuote("invoice.exe", None, b"data")]:
            with self.subTest(name=upload.file_name), self.assertRaises(QuoteFileError):
                self.service.review(upload, self.agreement)

    def test_price_check_uses_sourced_full_total_not_amount_payable(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final",
                              "total_pence": 330000, "amount_due_pence": 230000, "summary": "Review.",
                              "price_reference": "gas_combi_replacement", "price_scope_matches": True,
                              "price_check": {"average_pence": 1, "source_url": "https://invalid.example"}})
        self.assertEqual(result.price_check.average_pence, 300000)
        self.assertEqual(result.price_check.comparison_total_pence, 330000)
        self.assertEqual(result.price_check.difference_percent, 10.0)
        self.assertEqual(result.price_check.verdict, "unclear")
        self.assertIn("checkatrade.com", result.price_check.source_url)
        self.assertNotIn("price_check", self.requests[0]["generationConfig"]["responseJsonSchema"]["properties"])

    def test_price_check_requires_supported_scope_final_total_and_currency(self):
        base = dict(is_invoice=True, currency="GBP", invoice_kind="final", total_pence=700000,
                    price_reference="standard_bathroom_renovation", price_scope_matches=True, summary="Review.")
        for change in [{"price_reference": "unsupported"}, {"price_scope_matches": False},
                       {"invoice_kind": "interim"}, {"currency": None}, {"total_pence": None}]:
            with self.subTest(change=change):
                result = invoice_price_check(InvoiceAnalysis(**{**base, **change}))
                self.assertIsNone(result.comparison_total_pence)
                self.assertIsNone(result.difference_percent)

    def test_existing_analysis_defaults_to_unavailable_reference(self):
        analysis = InvoiceAnalysis(is_invoice=True, summary="Legacy review.")
        self.assertIsNone(analysis.price_check.average_pence)


class ProjectServiceTests(unittest.TestCase):
    def test_uk_tax_year_boundary(self):
        self.assertEqual(tax_year_start(date(2026, 4, 5)), date(2025, 4, 6))
        self.assertEqual(tax_year_start(date(2026, 4, 6)), date(2026, 4, 6))

    def test_empty_account_has_no_sample_project(self):
        repository = Mock()
        repository.current.return_value = None
        self.assertIsNone(ProjectService(repository, Mock()).current(uuid4()))

    def test_ownership_checked_before_writes_and_ai(self):
        repository, ai = Mock(), Mock()
        repository.get.return_value = None
        service = ProjectService(repository, ai)
        with self.assertRaises(ProjectNotFound):
            service.review_invoice(uuid4(), uuid4(), UploadedQuote("invoice.pdf", "application/pdf", b"pdf"))
        ai.review.assert_not_called()
        repository.save_invoice.assert_not_called()

    def test_projects_validate_dates_and_serialize_camel_case(self):
        data = dict(title="Boiler", location="London", traderName="Heating Ltd", quoteScope="Replace boiler",
                    acceptedQuotePence=10000, startedOn="2026-12-01", completionDueOn="2026-12-10")
        project = ProjectCreate.model_validate(data)
        self.assertEqual(project.started_on, date(2026, 12, 1))
        self.assertEqual(project.model_dump(by_alias=True)["acceptedQuotePence"], 10000)
        with self.assertRaises(ValidationError):
            ProjectCreate.model_validate({**data, "completionDueOn": "2026-11-30"})


@unittest.skipUnless(os.environ.get("DDI_TEST_DATABASE") == "1", "Set DDI_TEST_DATABASE=1 for rollback-only DB tests")
class ProjectEndpointTests(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(_conninfo(), row_factory=psycopg.rows.dict_row)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        owner = self.conn.execute(
            "INSERT INTO users (email, account_type, password_hash) VALUES (%s, 'homeowner', 'test-login-disabled') RETURNING id",
            (f"project-test-{uuid4()}@example.com",),
        ).fetchone()
        self.user = User(id=owner["id"], email="test@example.com", account_type="homeowner", created_at=datetime.now(UTC))
        self.conn.execute("INSERT INTO subscriptions (user_id, plan) VALUES (%s, 'project_pass')", (owner["id"],))
        app.dependency_overrides[get_connection] = lambda: self.conn
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.client.close()

    def create_project(self):
        response = self.client.post("/api/projects", json={
            "title": "Database test boiler", "location": "Test address", "traderName": "Test trader",
            "quoteScope": "Remove old boiler and fit replacement, VAT included", "acceptedQuotePence": 10000,
            "completionDueOn": "2026-12-31",
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_real_project_payment_change_invoice_and_reload(self):
        self.assertIsNone(self.client.get("/api/projects/current").json())
        project = self.create_project()
        project_id = project["id"]
        self.assertEqual(project["acceptedQuotePence"], 10000)
        self.assertEqual(project["reminders"][0]["title"], "Completion due")
        payment = self.client.post(f"/api/projects/{project_id}/payments", json={
            "amountPence": 2000, "kind": "deposit", "paidOn": "2026-12-06",
        })
        self.assertEqual(payment.status_code, 201, payment.text)
        self.assertEqual(payment.json()["paidPence"], 2000)
        self.assertEqual(payment.json()["stage"], "deposit_paid")
        started = self.client.post(f"/api/projects/{project_id}/start")
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json()["stage"], "in_progress")
        change = self.client.post(f"/api/projects/{project_id}/changes", json={
            "amountPence": 1000, "description": "Valve", "agreedVia": "email", "agreedOn": "2026-12-06",
        })
        self.assertEqual(change.status_code, 201, change.text)
        analysis = InvoiceAnalysis(is_invoice=True, currency="GBP", invoice_kind="final", total_pence=11000,
                                   amount_due_pence=9000, summary="Check original.",
                                   line_items=[{"description": "Work", "total_pence": 11000}])
        with patch.object(InvoiceService, "review", return_value=analysis):
            response = self.client.post(f"/api/projects/{project_id}/invoices", files={
                "file": ("invoice.pdf", b"%PDF-test", "application/pdf"),
            })
        self.assertEqual(response.status_code, 201, response.text)
        reloaded = self.client.get("/api/projects/current").json()
        self.assertEqual(reloaded["stage"], "final_invoice")
        self.assertEqual(reloaded["invoices"][0]["analysis"]["amount_due_pence"], 9000)
        self.assertEqual(reloaded["invoices"][0]["fileName"], "invoice.pdf")
        self.assertEqual(reloaded["invoices"][0]["status"], "to_check")
        self.assertEqual(self.conn.execute("SELECT count(*) AS count FROM invoice_line_items WHERE invoice_id = %s",
                                          (reloaded["invoices"][0]["id"],)).fetchone()["count"], 1)
        invoice_id = reloaded["invoices"][0]["id"]
        checked = self.client.post(f"/api/projects/{project_id}/invoices/{invoice_id}/price-check", json={
            "reference": "gas_combi_replacement", "scope_matches": True,
        })
        self.assertEqual(checked.status_code, 200, checked.text)
        price = self.client.get(f"/api/projects/{project_id}").json()["invoices"][0]["analysis"]["price_check"]
        self.assertEqual(price["average_pence"], 300000)
        self.assertEqual(price["comparison_total_pence"], 11000)
        self.assertIn("checkatrade.com", price["source_url"])
        self.assertEqual(checked.json()["invoices"][0]["status"], "to_check")
        self.assertEqual(self.client.post(f"/api/projects/{project_id}/invoices/{uuid4()}/price-check", json={
            "reference": "gas_combi_replacement", "scope_matches": True,
        }).status_code, 404)
        self.assertEqual(self.client.post(f"/api/projects/{project_id}/invoices/{invoice_id}/price-check", json={
            "reference": "invented_reference", "scope_matches": True,
        }).status_code, 422)
        paid = self.client.post(f"/api/projects/{project_id}/payments", json={
            "amountPence": 9000, "kind": "final", "paidOn": "2026-12-06",
        })
        self.assertEqual(paid.status_code, 201)
        self.assertEqual(paid.json()["stage"], "paid")
        other_project_id = self.create_project()["id"]
        self.assertEqual(self.client.post(f"/api/projects/{other_project_id}/invoices/{invoice_id}/price-check", json={
            "reference": "gas_combi_replacement", "scope_matches": True,
        }).status_code, 404)

    def test_other_owner_cannot_read_or_mutate_project(self):
        project_id = self.create_project()["id"]
        other = self.conn.execute(
            "INSERT INTO users (email, account_type, password_hash) VALUES (%s, 'homeowner', 'x') RETURNING id",
            (f"other-{uuid4()}@example.com",),
        ).fetchone()
        self.conn.execute("INSERT INTO subscriptions (user_id, plan) VALUES (%s, 'project_pass')", (other["id"],))
        self.user = self.user.model_copy(update={"id": other["id"]})
        self.assertIsNone(self.client.get("/api/projects/current").json())
        self.assertEqual(self.client.get(f"/api/projects/{project_id}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/projects/{project_id}/payments", json={
            "amountPence": 10, "kind": "other", "paidOn": "2026-12-06",
        }).status_code, 404)
        self.assertEqual(self.client.post(f"/api/projects/{project_id}/invoices/{uuid4()}/price-check", json={
            "reference": "gas_combi_replacement", "scope_matches": True,
        }).status_code, 404)
        with patch.object(InvoiceService, "review") as ai:
            self.assertEqual(self.client.post(f"/api/projects/{project_id}/invoices", files={
                "file": ("invoice.pdf", b"pdf", "application/pdf"),
            }).status_code, 404)
            ai.assert_not_called()

    def test_landlord_projects_reuse_owned_rental_property(self):
        self.conn.execute("UPDATE users SET account_type = 'landlord' WHERE id = %s", (self.user.id,))
        first = self.create_project()
        property_id = first["propertyId"]
        property_row = self.conn.execute("SELECT is_rental FROM properties WHERE id = %s", (property_id,)).fetchone()
        self.assertTrue(property_row["is_rental"])
        response = self.client.post("/api/projects", json={
            "propertyId": property_id, "title": "Second job", "location": "Ignored client address",
            "traderName": "Second trader", "quoteScope": "Repair tap", "acceptedQuotePence": 10000,
        })
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["propertyId"], property_id)
        self.assertEqual(response.json()["location"], "Test address")
        self.assertEqual(self.conn.execute("SELECT count(*) AS count FROM properties WHERE owner_id = %s",
                                          (self.user.id,)).fetchone()["count"], 1)
        self.user = self.user.model_copy(update={"id": uuid4()})
        self.assertEqual(self.client.post("/api/projects", json={
            "propertyId": property_id, "title": "Forbidden", "location": "Test", "traderName": "Test",
            "quoteScope": "Test", "acceptedQuotePence": 10,
        }).status_code, 404)

    def test_unauthenticated_project_request_is_rejected(self):
        del app.dependency_overrides[get_current_user]
        self.assertEqual(self.client.get("/api/projects/current").status_code, 401)

    def test_landlord_overview_is_real_owner_scoped_and_requires_landlord(self):
        self.assertEqual(self.client.get("/api/landlord/overview").status_code, 403)
        self.conn.execute("UPDATE users SET account_type = 'landlord' WHERE id = %s", (self.user.id,))
        self.user = self.user.model_copy(update={"account_type": "landlord"})
        empty = self.client.get("/api/landlord/overview")
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual(empty.json()["properties"], [])
        self.assertEqual(empty.json()["projects"], [])
        created = self.client.post("/api/landlord/properties", json={"addressLine1": "Rental address", "bedrooms": 2})
        self.assertEqual(created.status_code, 201, created.text)
        property_id = created.json()["properties"][0]["id"]
        job = self.client.post("/api/projects", json={"propertyId": property_id, "location": "Ignored",
            "title": "Rental boiler", "traderName": "Heating Ltd", "quoteScope": "Boiler replacement", "acceptedQuotePence": 300000,
            "completionDueOn": "2027-01-20"})
        self.assertEqual(job.status_code, 201, job.text)
        project_id = job.json()["id"]
        today = date.today()
        self.client.post(f"/api/projects/{project_id}/payments", json={"amountPence": 90000, "kind": "deposit", "paidOn": today.isoformat()})
        self.conn.execute("UPDATE jobs SET tax_category = 'repairs_maintenance', tax_category_confirmed = true WHERE id = %s", (project_id,))
        self.conn.execute("INSERT INTO certificates (property_id, cert_type, issued_on, expires_on) VALUES (%s, 'gas_safety', %s, %s)",
                          (property_id, today, today))
        unassigned = self.conn.execute("INSERT INTO jobs (owner_id, title, tax_category, tax_category_confirmed) "
                           "VALUES (%s, 'Unassigned repair', 'repairs_maintenance', true) RETURNING id", (self.user.id,)).fetchone()
        self.conn.execute("INSERT INTO payments (job_id, kind, amount_pence, paid_on) VALUES (%s, 'other', 5000, %s)",
                  (unassigned["id"], today))
        overview = self.client.get("/api/landlord/overview")
        self.assertEqual(overview.status_code, 200, overview.text)
        data = overview.json()
        self.assertEqual(len(data["properties"]), 1)
        self.assertEqual(data["openJobs"], 2)
        self.assertEqual(data["paidThisTaxYearPence"], 95000)
        self.assertEqual(data["repairSpendPence"], 95000)
        self.assertEqual(data["properties"][0]["spendPence"], 90000)
        self.assertEqual(data["certificatesDue"], 1)
        self.assertEqual(data["traders"][0]["name"], "Heating Ltd")
        self.assertTrue(any(event["id"] == f"deadline:{project_id}" and event["due"] == "2027-01-20" for event in data["events"]))
        self.user = self.user.model_copy(update={"id": uuid4()})
        isolated = self.client.get("/api/landlord/overview").json()
        self.assertEqual(isolated["properties"], [])
        self.assertEqual(isolated["projects"], [])
        self.assertEqual(isolated["events"], [])


if __name__ == "__main__":
    unittest.main()