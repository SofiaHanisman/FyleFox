import json
import unittest
from email.message import EmailMessage
from unittest.mock import patch

import httpx
from google import genai
from google.genai import types

from app.core.config import Settings
from app.schemas.quote import AuditFacts
from app.services.quote_audit import check_arithmetic
from app.services.quote_summary_service import (
    QuoteAnalysisRateLimited,
    QuoteAnalysisRefused,
    QuoteAnalysisUnavailable,
    QuoteFileError,
    QuoteSummaryService,
    UploadedQuote,
)


class QuoteSummaryServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = QuoteSummaryService(Settings(_env_file=None, gemini_api_key="test-key"))
        self.requests = []

    def run_with_response(self, response, uploads=None):
        def handle_request(request):
            self.requests.append(request)
            return response(request) if callable(response) else response

        client = genai.Client(
            api_key="test-key",
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(handle_request)}),
        )
        with patch("app.services.quote_summary_service.genai.Client", return_value=client):
            return self.service.summarise(uploads or [UploadedQuote("quote.pdf", "application/pdf", b"%PDF-test")])

    def test_sends_files_and_returns_structured_summary(self):
        analysis = {
            "job_type": "Boiler replacement",
            "region": None,
            "quotes": [{
                "label": "A",
                "is_quote": True,
                "price_check": {"verdict": "unclear", "note": "Not enough information."},
                "scope": [],
                "questions_to_ask": [],
                "line_item_count": 0,
            }],
            "price_range": None,
            "overall_note": "One quote was reviewed.",
        }
        response = httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(analysis)}]}, "finishReason": "STOP"}]
        })
        result = self.run_with_response(response)
        body = json.loads(self.requests[0].content)
        parts = body["contents"][0]["parts"]
        self.assertIn("Quote A", parts[0]["text"])
        self.assertEqual(parts[1]["inlineData"]["mimeType"], "application/pdf")
        self.assertEqual(parts[1]["inlineData"]["data"], "JVBERi10ZXN0")
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("responseSchema", body["generationConfig"])
        self.assertEqual(result.quotes[0].file_name, "quote.pdf")
        self.assertEqual(result.model, "gemini-3.5-flash-lite")

    def test_email_body_and_image_attachment_are_parts(self):
        message = EmailMessage()
        message["Subject"] = "Quote"
        message.set_content("Please see the attached quote.")
        message.add_attachment(b"image-data", maintype="image", subtype="png", filename="quote.png")
        upload = UploadedQuote("quote.eml", "message/rfc822", message.as_bytes())
        response = httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
        with self.assertRaises(QuoteAnalysisRefused):
            self.run_with_response(response, [upload])
        parts = json.loads(self.requests[0].content)["contents"][0]["parts"]
        self.assertIn("Please see the attached quote.", parts[1]["text"])
        self.assertEqual(parts[2]["inlineData"]["mimeType"], "image/png")

    def test_provider_errors_are_translated(self):
        for status_code, error_type in [(400, QuoteFileError), (403, QuoteAnalysisUnavailable), (429, QuoteAnalysisRateLimited), (500, QuoteAnalysisUnavailable)]:
            with self.subTest(status_code=status_code):
                response = httpx.Response(status_code, json={"error": {"message": "Request failed", "status": "ERROR"}})
                with self.assertRaises(error_type):
                    self.run_with_response(response)

    def test_missing_key_and_invalid_output_are_unavailable(self):
        self.service.settings.gemini_api_key = ""
        with self.assertRaises(QuoteAnalysisUnavailable):
            self.service.summarise([UploadedQuote("quote.pdf", "application/pdf", b"pdf")])
        self.service.settings.gemini_api_key = "test-key"
        response = httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "not json"}]}, "finishReason": "STOP"}]
        })
        with self.assertRaises(QuoteAnalysisUnavailable):
            self.run_with_response(response)

    def test_rejects_oversized_uploads(self):
        with self.assertRaises(QuoteFileError):
            self.service.summarise([UploadedQuote("quote.pdf", "application/pdf", b"x" * (14 * 1024 * 1024 + 1))])

    def test_recalculates_reported_errors(self):
        facts = AuditFacts.model_validate({
            "line_items": [
                {"description": "Tiles", "section": "Materials", "quantity": 12, "unit_price": 34, "printed_amount": 512, "currency": "GBP"},
                *[{"description": f"Material {index}", "section": "Materials", "printed_amount": 925, "currency": "GBP"} for index in range(13)],
                {"description": "Other", "section": "Materials", "printed_amount": 0, "currency": "GBP"},
            ],
            "line_items_complete": True,
            "sections": [{"name": "Materials", "printed_total": 12437, "items_complete": True}],
            "subtotal_components": [12437, 8320, 1500],
            "subtotal_components_complete": True,
            "printed_subtotal": 22257,
            "vat_rate_percent": 20,
            "printed_vat": 4896.54,
            "printed_total": 27153.54,
            "payment_percentages": [50, 40, 20],
            "payment_plan_complete": True,
        })
        findings = check_arithmetic(facts)
        details = " ".join(f"{finding.title} {finding.detail}" for finding in findings)
        for expected in ["512.00", "408.00", "12437.00", "12537.00", "4896.54", "4451.40", "110%", "Total depends on inconsistent figures"]:
            self.assertIn(expected, details)
        self.assertNotIn("Total calculation", details)

    def test_incomplete_or_matching_inputs_do_not_create_calculation_findings(self):
        facts = AuditFacts.model_validate({
            "line_items": [{"description": "Tiles", "section": "Materials", "quantity": 12, "unit_price": 34, "printed_amount": 408}],
            "sections": [{"name": "Materials", "printed_total": 500, "items_complete": False}],
            "printed_subtotal": 408, "vat_rate_percent": 20, "printed_vat": 81.6, "printed_total": 489.6,
            "payment_percentages": [50, 40], "payment_plan_complete": False,
        })
        self.assertEqual(check_arithmetic(facts), [])

    def test_subtotal_total_and_mixed_currencies(self):
        facts = AuditFacts.model_validate({
            "subtotal_components": [100, 200], "subtotal_components_complete": True,
            "printed_subtotal": 310, "vat_rate_percent": 20, "printed_vat": 62, "printed_total": 400,
        })
        titles = [finding.title for finding in check_arithmetic(facts)]
        self.assertIn("Overall subtotal", titles)
        self.assertIn("Total calculation", titles)
        mixed = AuditFacts.model_validate({**facts.model_dump(), "line_items": [
            {"description": "Foreign item", "section": "", "printed_amount": 10, "currency": "USD"}
        ]})
        self.assertNotIn("Overall subtotal", [finding.title for finding in check_arithmetic(mixed)])

    def test_complete_extraction_counts_every_line(self):
        response = httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps({
            "quotes": [{"label": "A", "is_quote": True,
                "price_check": {"verdict": "unclear", "note": "Unknown"}, "scope": [], "questions_to_ask": [],
                "audit_facts": {"line_items_complete": True, "line_items": [
                    {"description": f"Item {index}", "section": "", "printed_amount": 100} for index in range(15)
                ]}}],
            "overall_note": "Check the details."
        })}]}, "finishReason": "STOP"}]})
        self.assertEqual(self.run_with_response(response).quotes[0].line_item_count, 15)

    def test_summary_keeps_price_estimate_but_suppresses_conflicts(self):
        response = httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps({
            "quotes": [{"label": "A", "is_quote": True, "vat_included": True, "warranty": "12 months",
                "price_check": {"verdict": "within_range", "note": "Looks typical"}, "scope": [],
                "questions_to_ask": [], "line_item_count": 15,
                "audit_facts": {"vat_conflict": True, "warranty_conflict": True},
                "audit_findings": [{"category": "conflict", "title": "VAT", "detail": "Conflicting VAT terms", "evidence": "Total and terms", "source": "calculation"}] }],
            "price_range": {"low": 1, "typical_low": 2, "typical_high": 3, "high": 4, "basis": "Guess"},
            "overall_note": "Check the details."
        })}]}, "finishReason": "STOP"}]})
        result = self.run_with_response(response)
        self.assertEqual(result.price_range.typical_high, 3)
        self.assertEqual(result.quotes[0].price_check.verdict.value, "within_range")
        self.assertIsNone(result.quotes[0].vat_included)
        self.assertIsNone(result.quotes[0].warranty)
        self.assertIsNone(result.quotes[0].line_item_count)
        self.assertEqual(result.quotes[0].audit_findings[0].source, "ai")


if __name__ == "__main__":
    unittest.main()