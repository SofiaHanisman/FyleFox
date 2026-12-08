"""Matching and checking rules for supplier documents. Pure functions, no AI and no database."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.schemas.business import CheckSettings

Doc = dict[str, Any]

TYPE_LABEL = {
    "invoice": "Invoice", "purchase_order": "Purchase order", "credit_note": "Credit note",
    "delivery_note": "Delivery note", "supplier_statement": "Statement",
}
REQUIRED = {
    "invoice": ("supplier_name", "reference", "issue_date", "total_pence"),
    "credit_note": ("supplier_name", "reference", "issue_date", "total_pence"),
    "purchase_order": ("supplier_name", "reference"),
    "delivery_note": ("supplier_name", "related_reference"),
    "supplier_statement": ("supplier_name",),
}
FIELD_LABEL = {
    "supplier_name": "supplier", "reference": "document number", "issue_date": "date", "total_pence": "total",
    "related_reference": "purchase order number",
}


@dataclass(frozen=True)
class Finding:
    document_id: UUID
    check_code: str
    fingerprint: str
    severity: str
    title: str
    explanation: str
    amount_pence: int | None = None
    related_document_id: UUID | None = None


_COMPANY_WORDS = re.compile(r"\b(ltd|limited|plc|llp|co|company|uk)\b")


def supplier_key(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", _COMPANY_WORDS.sub(" ", (name or "").lower()))


def ref_key(reference: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (reference or "").upper())


def item_key(description: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]", " ", description.lower()).split())


def money(pence: int) -> str:
    return f"{'-' if pence < 0 else ''}£{abs(pence) / 100:,.2f}"


def _qty(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _label(doc: Doc) -> str:
    kind = TYPE_LABEL[doc["doc_type"]]
    return f"{kind} {doc['reference']}" if doc.get("reference") else f"this {kind.lower()}"


def _order(doc: Doc) -> tuple:
    return (doc.get("issue_date") or date.min, doc["uploaded_at"], str(doc["id"]))


def _closest(key: str, keys: list[str]) -> str | None:
    if key in keys:
        return key
    return next((candidate for candidate in keys if candidate and (candidate in key or key in candidate)), None)


def _missing_fields(doc: Doc) -> list[Finding]:
    missing = [FIELD_LABEL[field] for field in REQUIRED[doc["doc_type"]] if doc.get(field) in (None, "")]
    if not missing:
        return []
    return [Finding(doc["id"], "missing_fields", "missing_fields", "medium", "Missing information",
                    f"The {', '.join(missing)} could not be found on this document. Check the document and fill "
                    "these in so it can be matched.")]


def _arithmetic(doc: Doc) -> list[Finding]:
    findings = []
    lines = doc.get("lines") or []
    for index, line in enumerate(lines):
        quantity, unit, total = line.get("quantity"), line.get("unit_price_pence"), line.get("total_pence")
        if quantity is None or unit is None or total is None:
            continue
        expected = int((Decimal(quantity) * unit).to_integral_value())
        if abs(expected - total) > 1:
            findings.append(Finding(
                doc["id"], "line_arithmetic", f"line:{index}", "high", "Line doesn't add up",
                f"'{line['description']}': {_qty(Decimal(quantity))} × {money(unit)} = {money(expected)}, "
                f"but the line shows {money(total)}.", total - expected))
    total = doc.get("total_pence")
    if doc["doc_type"] == "supplier_statement" or total is None:
        return findings
    vat = doc.get("vat_pence") or 0
    line_totals = [line["total_pence"] for line in lines if line.get("total_pence") is not None]
    if line_totals:
        subtotal = sum(line_totals)
        if total not in (subtotal, subtotal + vat):
            vat_text = f" plus {money(vat)} VAT" if vat else ""
            findings.append(Finding(
                doc["id"], "total_arithmetic", "totals", "high", "Total doesn't add up",
                f"The lines add up to {money(subtotal)}{vat_text} = {money(subtotal + vat)}, but the document "
                f"total is {money(total)}.", total - subtotal - vat))
    elif doc.get("net_pence") is not None and doc.get("vat_pence") is not None and doc["net_pence"] + vat != total:
        findings.append(Finding(
            doc["id"], "total_arithmetic", "totals", "high", "Total doesn't add up",
            f"Net {money(doc['net_pence'])} plus VAT {money(vat)} = {money(doc['net_pence'] + vat)}, but the "
            f"document total is {money(total)}.", total - doc["net_pence"] - vat))
    return findings


def _duplicates(invoices: list[Doc], window_days: int) -> list[Finding]:
    findings = []
    ordered = sorted(invoices, key=_order)
    for index, doc in enumerate(ordered):
        supplier = supplier_key(doc.get("supplier_name"))
        if not supplier:
            continue
        for earlier in ordered[:index]:
            if supplier_key(earlier.get("supplier_name")) != supplier:
                continue
            if ref_key(doc.get("reference")) and ref_key(doc.get("reference")) == ref_key(earlier.get("reference")):
                findings.append(Finding(
                    doc["id"], "duplicate", f"dup_ref:{earlier['id']}", "high", "Duplicate invoice number",
                    f"{doc['supplier_name']} invoice {doc['reference']} is already in FylFox (added "
                    f"{earlier['uploaded_at']:%d %b %Y}). Paying both would pay the same invoice twice.",
                    doc.get("total_pence"), earlier["id"]))
                break
            same_amount = doc.get("total_pence") is not None and doc.get("total_pence") == earlier.get("total_pence")
            if same_amount and doc.get("issue_date") and earlier.get("issue_date"):
                days = abs((doc["issue_date"] - earlier["issue_date"]).days)
                if days <= window_days:
                    findings.append(Finding(
                        doc["id"], "possible_duplicate", f"dup_amount:{earlier['id']}", "medium", "Possible duplicate",
                        f"Same supplier and amount ({money(doc['total_pence'])}) as {_label(earlier)} dated "
                        f"{earlier['issue_date']:%d %b %Y}, {days} day{'s' if days != 1 else ''} apart. Check this "
                        "is a separate charge before paying.", doc["total_pence"], earlier["id"]))
                    break
    return findings


def _po_for(invoice: Doc, po_index: dict[str, list[Doc]]) -> tuple[Doc | None, list[Doc]]:
    candidates = po_index.get(ref_key(invoice.get("related_reference")), [])
    supplier = supplier_key(invoice.get("supplier_name"))
    return next((po for po in candidates if supplier_key(po.get("supplier_name")) == supplier), None), candidates


def _purchase_orders(invoices: list[Doc], po_index: dict[str, list[Doc]], tolerance: Decimal) -> list[Finding]:
    findings = []
    by_po: dict[UUID, list[Doc]] = defaultdict(list)
    factor = 1 + tolerance / 100
    tolerance_text = f" (allowed difference {tolerance.normalize():f}%)" if tolerance else ""
    for invoice in invoices:
        # Unread invoices are already flagged as missing information; matching them would only add noise.
        if not invoice.get("supplier_name"):
            continue
        if not ref_key(invoice.get("related_reference")):
            findings.append(Finding(
                invoice["id"], "missing_po", "missing_po", "medium", "No purchase order number",
                "This invoice doesn't quote a purchase order number, so it can't be matched to what was ordered. "
                "Ask the supplier for the PO number or match it by hand."))
            continue
        po, candidates = _po_for(invoice, po_index)
        if not candidates:
            findings.append(Finding(
                invoice["id"], "po_not_found", "po_not_found", "medium", "Purchase order not in FylFox",
                f"Purchase order {invoice['related_reference']} isn't in FylFox yet. Upload it so this invoice can "
                "be checked against what was ordered."))
            continue
        if po is None:
            findings.append(Finding(
                invoice["id"], "po_other_supplier", "po_other_supplier", "high", "Purchase order is for another supplier",
                f"{invoice['related_reference']} was raised for {candidates[0].get('supplier_name') or 'a different supplier'}, "
                f"not {invoice.get('supplier_name') or 'this supplier'}.", None, candidates[0]["id"]))
            continue
        by_po[po["id"]].append(invoice)
        ordered = {item_key(line["description"]): line for line in po.get("lines") or []}
        for line in invoice.get("lines") or []:
            key = item_key(line["description"])
            match_key = _closest(key, list(ordered))
            if match_key is None:
                if line.get("total_pence"):
                    findings.append(Finding(
                        invoice["id"], "not_ordered", f"not_ordered:{key}", "medium", "Item not on the purchase order",
                        f"'{line['description']}' ({money(line['total_pence'])}) isn't on purchase order {po['reference']}.",
                        line["total_pence"], po["id"]))
                continue
            match = ordered[match_key]
            quantity, ordered_quantity = line.get("quantity"), match.get("quantity")
            unit = line.get("unit_price_pence") or match.get("unit_price_pence")
            if quantity is not None and ordered_quantity is not None and Decimal(quantity) > Decimal(ordered_quantity):
                extra = Decimal(quantity) - Decimal(ordered_quantity)
                findings.append(Finding(
                    invoice["id"], "quantity_over", f"qty:{key}", "high", "More invoiced than ordered",
                    f"Purchase order {po['reference']} ordered {_qty(Decimal(ordered_quantity))} of '{line['description']}'; "
                    f"this invoice charges for {_qty(Decimal(quantity))}.",
                    int((extra * unit).to_integral_value()) if unit else None, po["id"]))
            invoiced_unit, ordered_unit = line.get("unit_price_pence"), match.get("unit_price_pence")
            if invoiced_unit is not None and ordered_unit is not None and invoiced_unit > ordered_unit * factor:
                findings.append(Finding(
                    invoice["id"], "price_over", f"price:{key}", "high", "Price higher than ordered",
                    f"'{line['description']}' is {money(invoiced_unit)} each on the invoice but {money(ordered_unit)} on "
                    f"purchase order {po['reference']}{tolerance_text}.",
                    int(((invoiced_unit - ordered_unit) * Decimal(quantity or 1)).to_integral_value()), po["id"]))
    pos = {po["id"]: po for group in po_index.values() for po in group}
    for po_id, matched in by_po.items():
        po = pos[po_id]
        invoiced = sum(invoice.get("total_pence") or 0 for invoice in matched)
        # Line checks already explain a single itemised invoice; this catches repeat billing against one order.
        if po.get("total_pence") is None or (len(matched) == 1 and matched[0].get("lines")):
            continue
        if invoiced > po["total_pence"] * factor:
            latest = max(matched, key=_order)
            findings.append(Finding(
                latest["id"], "over_po_total", f"over_po:{po_id}", "high", "Invoiced more than the order total",
                f"{len(matched)} invoice{'s' if len(matched) != 1 else ''} against purchase order {po['reference']} "
                f"total {money(invoiced)}, but the order was for {money(po['total_pence'])}.",
                invoiced - po["total_pence"], po_id))
    return findings


def _deliveries(invoices: list[Doc], po_index: dict[str, list[Doc]], deliveries: list[Doc]) -> list[Finding]:
    findings = []
    by_po: dict[UUID, tuple[Doc, list[Doc]]] = {}
    for invoice in invoices:
        po, _ = _po_for(invoice, po_index)
        if po is not None:
            by_po.setdefault(po["id"], (po, []))[1].append(invoice)
    for po, matched in by_po.values():
        supplier = supplier_key(po.get("supplier_name"))
        notes = [note for note in deliveries if ref_key(note.get("related_reference")) == ref_key(po.get("reference"))
                 and supplier_key(note.get("supplier_name")) == supplier]
        if not notes:
            continue
        delivered: dict[str, Decimal] = defaultdict(Decimal)
        for note in notes:
            for line in note.get("lines") or []:
                if line.get("quantity") is not None:
                    delivered[item_key(line["description"])] += Decimal(line["quantity"])
        invoiced: dict[str, Decimal] = defaultdict(Decimal)
        details: dict[str, tuple[str, int | None]] = {}
        for invoice in matched:
            for line in invoice.get("lines") or []:
                if line.get("quantity") is None:
                    continue
                key = _closest(item_key(line["description"]), list(delivered)) or item_key(line["description"])
                invoiced[key] += Decimal(line["quantity"])
                details[key] = (line["description"], line.get("unit_price_pence"))
        latest = max(matched, key=_order)
        for key, quantity in invoiced.items():
            received = delivered.get(key, Decimal(0))
            if quantity > received:
                description, unit = details[key]
                findings.append(Finding(
                    latest["id"], "delivery_shortfall", f"delivery:{key}", "high", "Invoiced more than delivered",
                    f"Delivery notes for purchase order {po['reference']} show {_qty(received)} of '{description}' "
                    f"received, but {_qty(quantity)} {'have been' if len(matched) > 1 else 'are'} invoiced.",
                    int(((quantity - received) * unit).to_integral_value()) if unit else None, notes[0]["id"]))
    return findings


def _credit_notes(credits: list[Doc], invoices: list[Doc]) -> list[Finding]:
    findings = []
    index = {(supplier_key(i.get("supplier_name")), ref_key(i.get("reference"))): i for i in invoices if i.get("reference")}
    for note in credits:
        reference = ref_key(note.get("related_reference"))
        if not reference:
            findings.append(Finding(
                note["id"], "credit_unlinked", "credit_unlinked", "low", "Credit note not linked to an invoice",
                "This credit note doesn't say which invoice it reduces. Note the invoice number so the credit is "
                "applied."))
            continue
        invoice = index.get((supplier_key(note.get("supplier_name")), reference))
        if invoice is None:
            findings.append(Finding(
                note["id"], "credit_invoice_missing", "credit_invoice_missing", "medium", "Invoice for this credit not in FylFox",
                f"{_label(note)} is for invoice {note['related_reference']}, which isn't in FylFox."))
            continue
        credit = abs(note["total_pence"]) if note.get("total_pence") is not None else None
        if credit is not None and invoice.get("total_pence") is not None:
            text = (f"{_label(note)} reduces this invoice by {money(credit)}. Pay {money(invoice['total_pence'] - credit)} "
                    f"rather than {money(invoice['total_pence'])}.")
        else:
            text = f"{_label(note)} applies to this invoice. Make sure the amount paid is reduced."
        findings.append(Finding(invoice["id"], "credit_note_on_file", f"credit:{note['id']}", "medium",
                                "Credit note to apply", text, credit, note["id"]))
    return findings


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-/]*")


def _statement_reference(description: str) -> str | None:
    tokens = [token for token in _TOKEN.findall(description) if any(c.isdigit() for c in token)]
    return next((t for t in tokens if any(c.isalpha() for c in t)), tokens[0] if tokens else None)


def _statements(statements: list[Doc], invoices: list[Doc]) -> list[Finding]:
    findings = []
    for statement in statements:
        supplier = supplier_key(statement.get("supplier_name"))
        index = {ref_key(i.get("reference")): i for i in invoices
                 if i.get("reference") and supplier_key(i.get("supplier_name")) == supplier}
        for line in statement.get("lines") or []:
            reference = _statement_reference(line["description"])
            if not reference:
                continue
            invoice = index.get(ref_key(reference))
            if invoice is None:
                amount = f" for {money(line['total_pence'])}" if line.get("total_pence") is not None else ""
                findings.append(Finding(
                    statement["id"], "statement_missing_invoice", f"stmt_missing:{ref_key(reference)}", "high",
                    "Invoice on statement not in FylFox",
                    f"{statement.get('supplier_name') or 'The supplier'}'s statement lists {reference}{amount}, but that "
                    "invoice isn't in FylFox. Ask for a copy before paying the statement.", line.get("total_pence")))
            elif (line.get("total_pence") is not None and invoice.get("total_pence") is not None
                  and line["total_pence"] != invoice["total_pence"]):
                findings.append(Finding(
                    statement["id"], "statement_amount", f"stmt_amount:{invoice['id']}", "medium",
                    "Statement amount differs",
                    f"The statement shows {money(line['total_pence'])} for {invoice['reference']}, but the invoice total "
                    f"is {money(invoice['total_pence'])}.", line["total_pence"] - invoice["total_pence"], invoice["id"]))
    return findings


def run_checks(documents: list[Doc], settings: CheckSettings) -> list[Finding]:
    by_type: dict[str, list[Doc]] = defaultdict(list)
    for doc in documents:
        by_type[doc["doc_type"]].append(doc)
    invoices = by_type["invoice"]
    po_index: dict[str, list[Doc]] = defaultdict(list)
    for po in by_type["purchase_order"]:
        if ref_key(po.get("reference")):
            po_index[ref_key(po["reference"])].append(po)

    findings = [finding for doc in documents for finding in _missing_fields(doc)]
    if settings.check_arithmetic:
        findings += [finding for doc in documents for finding in _arithmetic(doc)]
    if settings.check_duplicates:
        findings += _duplicates(invoices, settings.duplicate_window_days)
    if settings.check_purchase_orders:
        findings += _purchase_orders(invoices, po_index, settings.price_tolerance_percent)
    if settings.check_deliveries:
        findings += _deliveries(invoices, po_index, by_type["delivery_note"])
    if settings.check_credit_notes:
        findings += _credit_notes(by_type["credit_note"], invoices)
    if settings.check_statements:
        findings += _statements(by_type["supplier_statement"], invoices)
    if settings.approval_threshold_pence is not None:
        findings += [
            Finding(doc["id"], "approval_needed", "approval", "low", "Needs sign-off",
                    f"This invoice is {money(doc['total_pence'])}, above your sign-off limit of "
                    f"{money(settings.approval_threshold_pence)}.", doc["total_pence"])
            for doc in invoices
            if doc.get("total_pence") is not None and doc["total_pence"] >= settings.approval_threshold_pence
        ]
    return findings
