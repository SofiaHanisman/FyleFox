import json
import unittest
from unittest.mock import patch

import httpx
from google import genai
from google.genai import types

from app.core.config import Settings
from app.schemas.quote import QuoteRecheckRequest
from app.services.quote_summary_service import QuoteFileError, QuoteSummaryService


def summary_payload():
    return {
        "job_type": "Boiler replacement",
        "region": None,
        "model": "test",
        "price_range": None,
        "overall_note": "Old note.",
        "quotes": [{
            "label": "A",
            "file_name": "quote.jpg",
            "is_quote": True,
            "trader_name": "Example Heating Ltd",
            "quoted_total": 2784.0,  # corrected by the user
            "vat_included": True,  # corrected by the user
            "price_check": {"verdict": "unclear", "note": "Total could not be read."},
            "scope": [{"item": "Flue & parts", "status": "included", "note": None}],
            "warranty": None,
            "deposit_percent": 50.0,
            "deposit_note": None,
            "questions_to_ask": ["Is VAT included?", "What is the total?"],
            "line_item_count": None,
            "audit_facts": {"line_items": [{"description": "Boiler", "section": "", "printed_amount": 1250.0}]},
            "audit_findings": [
                {"category": "missing_information", "title": "Total unreadable", "detail": "d", "evidence": "e", "source": "ai"},
                {"category": "calculation", "title": "VAT mismatch", "detail": "d", "evidence": "e", "source": "calculation"},
            ],
        }],
    }


class QuoteRecheckTests(unittest.TestCase):
    def setUp(self):
        self.service = QuoteSummaryService(Settings(_env_file=None, gemini_api_key="test-key"))
        self.requests = []

    def run_recheck(self, analysis, corrections=None):
        def handle_request(request):
            self.requests.append(request)
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(analysis)}]}, "finishReason": "STOP"}]
            })

        client = genai.Client(
            api_key="test-key",
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(handle_request)}),
        )
        request = QuoteRecheckRequest.model_validate({
            "summary": summary_payload(),
            "corrections": corrections or [
                {"label": "A", "field": "quoted_total"},
                {"label": "A", "field": "vat_included"},
            ],
        })
        with patch("app.services.quote_summary_service.genai.Client", return_value=client):
            return self.service.recheck(request)

    def test_rewrites_ai_parts_and_keeps_corrected_values(self):
        analysis = {
            "quotes": [{
                "label": "A",
                "price_check": {"verdict": "within_range", "note": "Typical for a combi swap."},
                "questions_to_ask": ["Could the deposit be lower?"],
                "audit_findings": [
                    {"category": "payment", "title": "High deposit", "detail": "d",
                     "evidence": "Corrected by you: deposit_percent = 50", "source": "ai"},
                    # The model must not be able to inject calculation findings.
                    {"category": "calculation", "title": "Fake", "detail": "d", "evidence": "e", "source": "calculation"},
                ],
            }],
            "price_range": None,
            "overall_note": "New note.",
        }
        result = self.run_recheck(analysis)

        quote = result.quotes[0]
        self.assertEqual(quote.quoted_total, 2784.0)
        self.assertTrue(quote.vat_included)
        self.assertEqual(quote.price_check.verdict.value, "within_range")
        self.assertEqual(quote.questions_to_ask, ["Could the deposit be lower?"])
        self.assertEqual([f.title for f in quote.audit_findings], ["High deposit", "VAT mismatch"])
        self.assertEqual(result.overall_note, "New note.")
        self.assertEqual(len(quote.audit_facts.line_items), 1)

        body = json.loads(self.requests[0].content)
        text = " ".join(part["text"] for part in body["contents"][0]["parts"])
        self.assertIn('"field": "quoted_total"', text)
        self.assertNotIn("line_items", text)
        self.assertIn("corrected", body["systemInstruction"]["parts"][0]["text"])

    def test_rejects_corrections_for_unknown_quotes(self):
        with self.assertRaises(QuoteFileError):
            self.run_recheck({"quotes": [], "overall_note": ""}, corrections=[{"label": "Z", "field": "warranty"}])
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
