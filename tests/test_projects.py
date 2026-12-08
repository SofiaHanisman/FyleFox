import json
import os
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import psycopg
from fastapi.testclient import TestClient
from google import genai
from google.genai import types
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.database import _conninfo, get_connection
from app.controllers.auth_controller import get_current_user
from app.main import app
from app.schemas.auth import User
from app.schemas.project import InvoiceAnalysis, InvoiceCorrection, ProjectCreate
from app.services.invoice_service import (
    InvoiceService, amounts_in_text, document_text, invoice_price_check, run_checks,
)
from app.services.project_service import ProjectNotFound, ProjectService
from app.services.landlord_service import tax_year_start
from app.services.quote_summary_service import (
    QuoteAnalysisRateLimited, QuoteAnalysisUnavailable, QuoteFileError, UploadedQuote,
)


SAMPLE_INVOICE = Path(__file__).resolve().parents[2] / "samples" / "sample-invoice-INV-2026-0457.pdf"


class InvoiceServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = InvoiceService(Settings(_env_file=None, gemini_api_key="test-key"))
        self.agreement = {"accepted_quote_pence": 10000, "paid_pence": 2000,
                          "changes": [{"description": "Extra radiator", "amount_pence": 1000}],
                          "quote_lines": [{"description": "Work", "total_pence": 10000}]}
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

    def test_sends_numbered_final_quote_and_hides_comparison_from_ai(self):
        self.review()
        text = self.requests[0]["contents"][0]["parts"][0]["text"]
        self.assertIn('"ref": "Q1"', text)
        self.assertIn('"ref": "C1"', text)
        self.assertNotIn("comparison", self.requests[0]["generationConfig"]["responseJsonSchema"]["properties"])

    def test_line_by_line_comparison_with_final_quote(self):
        self.agreement = {"accepted_quote_pence": 300000, "paid_pence": 0,
                          "changes": [{"description": "Extra radiator", "amount_pence": 25000},
                                      {"description": "Keep old towel rail", "amount_pence": -5000}],
                          "quote_lines": [{"description": "Boiler", "total_pence": 200000},
                                          {"description": "Labour", "total_pence": 80000},
                                          {"description": "Flush", "total_pence": 20000}]}
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final", "total_pence": 345000,
                              "summary": "Review.", "line_items": [
            {"description": "Boiler supply", "total_pence": 200000, "match": "item", "matches_ref": "q1"},
            {"description": "Installation", "total_pence": 90000, "match": "item", "matches_ref": "Q2"},
            {"description": "Radiator", "total_pence": 25000, "match": "item", "matches_ref": "C1"},
            {"description": "Towel rail credit", "total_pence": 5000, "match": "item", "matches_ref": "C2"},
            {"description": "Call-out fee", "total_pence": 30000, "match": "not_in_quote"},
        ]})
        comparison = result.comparison
        self.assertEqual(comparison.final_quote_pence, 320000)
        self.assertEqual(comparison.difference_pence, 25000)
        self.assertTrue(comparison.itemised)
        statuses = {row.ref or row.description: row.status for row in comparison.rows}
        self.assertEqual(statuses, {"Q1": "matches", "Q2": "over", "Q3": "not_invoiced", "C1": "matches",
                                    "C2": "matches", "Call-out fee": "not_agreed"})

    def test_read_check_confirms_amounts_add_up(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final", "total_pence": 12000,
                              "vat_added_pence": 2000, "credited_pence": 2000, "amount_due_pence": 10000,
                              "summary": "Review.", "line_items": [
            {"description": "Work", "total_pence": 7000}, {"description": "Parts", "total_pence": 3000}]})
        self.assertEqual(result.read_check.status, "consistent")
        self.assertEqual(len(result.read_check.passed), 2)
        self.assertNotIn("read_check", self.requests[0]["generationConfig"]["responseJsonSchema"]["properties"])

    def test_read_check_flags_amounts_that_do_not_add_up(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final", "total_pence": 10000,
                              "amount_due_pence": 9000, "summary": "Review.", "line_items": [
            {"description": "Work", "total_pence": 8000}, {"description": "Parts", "total_pence": 3000}]})
        self.assertEqual(result.read_check.status, "inconsistent")
        self.assertIn("£110.00", result.read_check.failed[0])
        self.assertIn("£90.00", result.read_check.failed[1])

    def test_match_reasons_and_calculations_explain_rows(self):
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final", "total_pence": 12000,
                              "summary": "Review.", "line_items": [
            {"description": "Labour and parts", "total_pence": 10500, "match": "item", "matches_ref": "Q1",
             "match_reason": "Same work as the quoted job."},
            {"description": "Radiator", "total_pence": 1000, "match": "item", "matches_ref": "C1"},
            {"description": "Parking", "total_pence": 500, "match": "not_in_quote", "match_reason": "Not quoted."}]})
        rows = {row.ref or row.description: row for row in result.comparison.rows}
        self.assertIn("Same work as the quoted job.", rows["Q1"].reasons[0])
        self.assertEqual(rows["Q1"].calculation, "Invoice £105.00 − quote £100.00 = £5.00 more.")
        self.assertIn("no reason given", rows["C1"].reasons[0])
        self.assertIn("1 quote items or 1 agreed changes", rows["Parking"].calculation)
        schema = self.requests[0]["generationConfig"]["responseJsonSchema"]
        self.assertIn("match_reason", schema["$defs"]["InvoiceLine"]["properties"])
        for server_only in ("in_document", "edited"):
            self.assertNotIn(server_only, schema["$defs"]["InvoiceLine"]["properties"])
        for server_only in ("document_amounts_pence", "user_checked"):
            self.assertNotIn(server_only, schema["properties"])

    def test_amounts_are_checked_against_document_text(self):
        self.assertEqual(amounts_in_text("Labour £1,050.00 · Filter 180.00 · 2 engineers"), [200, 18000, 105000])
        analysis = InvoiceAnalysis(is_invoice=True, currency="GBP", total_pence=123000, summary="Review.",
                                   document_amounts_pence=[105000, 18000],
                                   line_items=[{"description": "Labour", "total_pence": 105000},
                                               {"description": "Filter", "total_pence": 18000}])
        run_checks(analysis, self.agreement)
        self.assertEqual([line.in_document for line in analysis.line_items], [True, True])
        self.assertEqual(analysis.read_check.document_text, "checked")
        self.assertEqual(analysis.read_check.status, "inconsistent")
        self.assertIn("£1,230.00 (invoice total)", analysis.read_check.failed[-1])

    @unittest.skipUnless(SAMPLE_INVOICE.exists(), "sample invoice PDF not present")
    def test_reads_amounts_from_sample_pdf_text(self):
        text = document_text(UploadedQuote("invoice.pdf", "application/pdf", SAMPLE_INVOICE.read_bytes()))
        amounts = amounts_in_text(text)
        for pence in (185000, 105000, 9500, 369000, 301000):
            self.assertIn(pence, amounts)

    def test_photos_are_not_text_checked(self):
        self.assertIsNone(document_text(UploadedQuote("invoice.jpg", "image/jpeg", b"jpeg")))
        self.assertIsNone(document_text(UploadedQuote("invoice.pdf", "application/pdf", b"%PDF-broken")))

    def test_grouped_invoice_lines_make_uninvoiced_items_unclear(self):
        self.agreement["quote_lines"].append({"description": "Materials", "total_pence": 0})
        result = self.review({"is_invoice": True, "currency": "GBP", "invoice_kind": "final", "total_pence": 11000,
                              "summary": "Review.", "line_items": [
            {"description": "All work and materials", "total_pence": 11000, "match": "several_items"}]})
        self.assertEqual([row.status for row in result.comparison.rows], ["unclear", "unclear", "unclear", "unclear"])

    def extract(self, extracted):
        def handle(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json={"candidates": [
                {"content": {"parts": [{"text": json.dumps(extracted)}]}, "finishReason": "STOP"}]})
        client = genai.Client(api_key="test-key", http_options=types.HttpOptions(
            client_args={"transport": httpx.MockTransport(handle)},
        ))
        with patch("app.services.invoice_service.genai.Client", return_value=client):
            return self.service.extract_quote_lines(UploadedQuote("quote.pdf", "application/pdf", b"%PDF-test"))

    def test_extracts_quote_lines_for_review(self):
        result = self.extract({"is_quote": True, "currency": "GBP", "total_pence": 280000, "note": "Check flue.",
                               "lines": [{"description": "Boiler", "total_pence": 200000},
                                         {"description": "Labour", "total_pence": 80000}]})
        self.assertEqual([line.total_pence for line in result.lines], [200000, 80000])
        self.assertEqual(result.model_dump(by_alias=True)["lines"][0]["totalPence"], 200000)
        properties = self.requests[0]["generationConfig"]["responseJsonSchema"]["properties"]
        self.assertIn("is_quote", properties)
        self.assertIn("lines", properties)

    def test_quote_extraction_rejects_unusable_documents(self):
        for extracted in [{"is_quote": False}, {"is_quote": True, "currency": "EUR", "lines": [{"description": "Work"}]},
                          {"is_quote": True, "currency": "GBP", "lines": []}]:
            with self.subTest(extracted=extracted), self.assertRaises(QuoteFileError):
                self.extract(extracted)

    def test_existing_analysis_defaults_to_unavailable_reference(self):
        analysis = InvoiceAnalysis(is_invoice=True, summary="Legacy review.")
        self.assertIsNone(analysis.price_check.average_pence)


class InvoiceCorrectionTests(unittest.TestCase):
    def test_corrections_recalculate_without_ai_and_mark_edited_lines(self):
        repository, ai = Mock(), Mock()
        owner, project_id, invoice_id = uuid4(), uuid4(), uuid4()
        repository.get.return_value = {"id": project_id}
        repository.details.return_value = {
            "title": "Boiler", "description": "Boiler", "accepted_quote_pence": 10000, "paid_pence": 0, "changes": [],
            "quote_lines": [{"id": uuid4(), "description": "Boiler", "total_pence": 6000},
                            {"id": uuid4(), "description": "Labour", "total_pence": 4000}],
        }
        original = InvoiceAnalysis(is_invoice=True, currency="GBP", total_pence=11000, summary="Review.",
                                   document_amounts_pence=[6000, 4000, 10000], line_items=[
            {"description": "Boiler", "total_pence": 6000, "match": "item", "matches_ref": "Q1", "match_reason": "Same boiler."},
            {"description": "Labour", "total_pence": 5000, "match": "not_in_quote", "match_reason": "Misread."}])
        repository.get_invoice.return_value = {"ai_review": {"analysis": original.model_dump(mode="json"), "model": "m"}}
        service = ProjectService(repository, ai)
        service.get = Mock()
        service.correct_invoice(owner, project_id, invoice_id, InvoiceCorrection.model_validate({
            "totalPence": 10000, "amountDuePence": None, "lines": [
                {"description": "Boiler", "totalPence": 6000, "match": "item", "matchesRef": "q1"},
                {"description": "Labour", "totalPence": 4000, "match": "item", "matchesRef": "Q2"}]}))
        ai.review.assert_not_called()
        saved = repository.save_checked_invoice.call_args.args[1]
        self.assertTrue(saved.user_checked)
        self.assertEqual([line.edited for line in saved.line_items], [False, True])
        self.assertEqual([row.status for row in saved.comparison.rows], ["matches", "matches"])
        self.assertIn("matched by you", saved.comparison.rows[1].reasons[0])
        self.assertEqual(saved.read_check.status, "consistent")
        self.assertTrue(all(line.in_document for line in saved.line_items))


class ProjectServiceTests(unittest.TestCase):
    def test_uk_tax_year_boundary(self):
        self.assertEqual(tax_year_start(date(2026, 4, 5)), date(2025, 4, 6))
        self.assertEqual(tax_year_start(date(2026, 4, 6)), date(2026, 4, 6))

    def test_job_list_marks_the_current_job(self):
        repository = Mock()
        current, past = uuid4(), uuid4()
        repository.current.return_value = {"id": current}
        base = dict(title="Job", location=None, trader_name=None, status="closed", created_at=datetime.now(UTC),
                    started_on=None, completion_due_on=None, final_quote_pence=None, paid_pence=0,
                    invoice_count=0, flagged_invoice_count=0)
        repository.list_for_owner.return_value = [{**base, "id": current, "status": "in_progress"}, {**base, "id": past}]
        jobs = ProjectService(repository, Mock()).list(uuid4())
        self.assertEqual([job.is_current for job in jobs], [True, False])
        self.assertEqual(jobs[0].model_dump(by_alias=True)["isCurrent"], True)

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
        # These tests check real plan limits, so prototype full access is switched off.
        app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={"prototype_full_access": False})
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

    def test_finished_job_moves_to_past_jobs(self):
        project = self.create_project()
        jobs = self.client.get("/api/projects").json()
        self.assertEqual([(job["id"], job["isCurrent"]) for job in jobs], [(project["id"], True)])
        finished = self.client.post(f"/api/projects/{project['id']}/finish")
        self.assertEqual(finished.status_code, 200, finished.text)
        self.assertIsNone(self.client.get("/api/projects/current").json())
        jobs = self.client.get("/api/projects").json()
        self.assertEqual((jobs[0]["status"], jobs[0]["isCurrent"]), ("closed", False))
        self.assertEqual(self.client.get(f"/api/projects/{project['id']}").status_code, 200)

    def test_itemised_final_quote_replaces_lines_and_total(self):
        project = self.create_project()
        self.assertEqual(len(project["quoteLines"]), 1)
        response = self.client.put(f"/api/projects/{project['id']}/final-quote", json={"lines": [
            {"description": "Boiler", "totalPence": 8000}, {"description": "Labour", "totalPence": 4000},
        ]})
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()
        self.assertEqual([line["description"] for line in updated["quoteLines"]], ["Boiler", "Labour"])
        self.assertEqual(updated["acceptedQuotePence"], 12000)
        self.assertEqual(updated["finalQuotePence"], 12000)
        empty = self.client.put(f"/api/projects/{project['id']}/final-quote", json={"lines": []})
        self.assertEqual(empty.status_code, 422)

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