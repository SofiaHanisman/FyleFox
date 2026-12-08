"""Mock AI extraction for supplier documents.

Stands in for the AI extraction service in the prototype: it reads the text layer of digital PDFs with
simple patterns and reports a confidence per field. Photos and scans return empty fields with zero
confidence, so a person enters them at the review step.
"""

import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from pypdf import PdfReader

from app.schemas.business import DocType

# Plan assumption: £0.030 of AI processing per document. Recorded so cost per document can be tracked.
MOCK_COST_PENCE = Decimal("3.000")

logging.getLogger("pypdf").setLevel(logging.CRITICAL)

_TYPE_WORDS: list[tuple[DocType, re.Pattern[str]]] = [
    ("credit_note", re.compile(r"credit\s*note|\bcn[-_ ]?\d", re.I)),
    ("purchase_order", re.compile(r"purchase\s*order|\bpo[-_ ]?\d", re.I)),
    ("delivery_note", re.compile(r"delivery\s*note|goods\s*received|\bdn[-_ ]?\d", re.I)),
    ("supplier_statement", re.compile(r"statement", re.I)),
    ("invoice", re.compile(r"invoice|\binv[-_ ]?\d", re.I)),
]
_REF = r"([A-Z0-9][A-Z0-9\-/]{1,40})"
_REFERENCE = re.compile(
    r"(?:invoice|credit\s*note|purchase\s*order|order|delivery\s*note|statement)\s*(?:no\.?|number|#|ref(?:erence)?)\s*[:#]?\s*"
    + _REF, re.I)
_PO_REF = re.compile(r"(?:p\.?o\.?|purchase\s*order|order)\s*(?:no\.?|number|#|ref(?:erence)?)?\s*[:#]\s*" + _REF, re.I)
_INVOICE_REF = re.compile(r"(?:against|for|re:?)?\s*invoice\s*(?:no\.?|number|#|ref(?:erence)?)?\s*[:#]\s*" + _REF, re.I)
_SUPPLIER = re.compile(r"^(?:from|supplier|seller|vendor)\s*[:\-]\s*(.+)$", re.I | re.M)
_DATE = r"(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"
_ISSUE_DATE = re.compile(r"(?:invoice\s*date|date\s*of\s*issue|tax\s*point|date)\s*[:\-]?\s*" + _DATE, re.I)
_DUE_DATE = re.compile(r"(?:due\s*date|payment\s*due|due)\s*[:\-]?\s*" + _DATE, re.I)
_AMOUNT = r"£?\s*(-?[\d,]+\.\d{2})"
_TOTAL = re.compile(r"^\s*(?:total\s*(?:due|payable|amount)?|amount\s*due|balance\s*due)\s*[:\-]?\s*" + _AMOUNT, re.I | re.M)
_VAT = re.compile(r"^\s*vat(?:\s*@\s*\d+%)?\s*[:\-]?\s*" + _AMOUNT, re.I | re.M)
_NET = re.compile(r"^\s*(?:sub\s*-?\s*total|net(?:\s*total)?)\s*[:\-]?\s*" + _AMOUNT, re.I | re.M)
_LINE = re.compile(r"^\s*(.+?)\s+(\d+(?:\.\d+)?)\s+(?:x\s+)?£?([\d,]+\.\d{2})\s+£?([\d,]+\.\d{2})\s*$", re.M)
_STATEMENT_LINE = re.compile(r"^\s*(\S*\d\S*)\s+(?:" + _DATE + r"\s+)?£?(-?[\d,]+\.\d{2})\s*$", re.M)


@dataclass
class Extraction:
    doc_type: DocType
    fields: dict = field(default_factory=dict)
    lines: list[dict] = field(default_factory=list)
    confidence: dict[str, float] = field(default_factory=dict)
    cost_pence: Decimal = MOCK_COST_PENCE


def _pence(text: str) -> int | None:
    try:
        return int((Decimal(text.replace(",", "")) * 100).to_integral_value())
    except InvalidOperation:
        return None


def _date(text: str) -> date | None:
    for pattern in ("%d/%m/%Y", "%d/%m/%y", "%d.%m.%Y", "%d-%m-%Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def pdf_text(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages[:20])
    except Exception:  # damaged or encrypted PDFs fall back to manual entry
        return ""


def _guess_type(text: str, file_name: str) -> DocType:
    for doc_type, pattern in _TYPE_WORDS:
        if pattern.search(text[:600]) or pattern.search(file_name):
            return doc_type
    return "invoice"


class MockDocumentExtractor:
    def extract(self, file_name: str, mime_type: str, data: bytes, doc_type: DocType | None = None) -> Extraction:
        text = pdf_text(data) if mime_type == "application/pdf" else ""
        result = Extraction(doc_type=doc_type or _guess_type(text, file_name))
        result.confidence["doc_type"] = 1.0 if doc_type else 0.6
        if len(text.strip()) < 20:
            return result

        def found(name: str, value: object, confidence: float) -> None:
            if value not in (None, ""):
                result.fields[name] = value
                result.confidence[name] = confidence

        supplier = _SUPPLIER.search(text)
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), None)
        found("supplier_name", supplier.group(1).strip()[:200] if supplier else first_line and first_line[:200],
              0.9 if supplier else 0.5)
        if match := _REFERENCE.search(text):
            found("reference", match.group(1), 0.9)
        related = _INVOICE_REF if result.doc_type == "credit_note" else _PO_REF
        for match in related.finditer(text):
            if match.group(1) != result.fields.get("reference"):
                found("related_reference", match.group(1), 0.85)
                break
        if match := _ISSUE_DATE.search(text):
            found("issue_date", _date(match.group(1)), 0.85)
        if match := _DUE_DATE.search(text):
            found("due_date", _date(match.group(1)), 0.8)
        totals = _TOTAL.findall(text)
        if totals:
            found("total_pence", _pence(totals[-1]), 0.9)
        if match := _VAT.search(text):
            found("vat_pence", _pence(match.group(1)), 0.85)
        if match := _NET.search(text):
            found("net_pence", _pence(match.group(1)), 0.85)

        if result.doc_type == "supplier_statement":
            result.lines = [{"description": f"{ref} {when}".strip(), "quantity": None, "unit_price_pence": None,
                             "total_pence": _pence(amount)} for ref, when, amount in _STATEMENT_LINE.findall(text)]
        else:
            for description, quantity, unit, total in _LINE.findall(text):
                if re.match(r"(sub\s*-?\s*total|total|vat|net)\b", description, re.I):
                    continue
                result.lines.append({"description": description.strip()[:500], "quantity": Decimal(quantity),
                                     "unit_price_pence": _pence(unit), "total_pence": _pence(total)})
        if result.lines:
            result.confidence["lines"] = 0.75
        return result


def get_document_extractor() -> MockDocumentExtractor:
    return MockDocumentExtractor()
