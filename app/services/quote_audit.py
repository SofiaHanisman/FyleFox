from decimal import Decimal, ROUND_HALF_UP

from app.schemas.quote import AuditFacts, AuditFinding


def _decimal(value: float) -> Decimal:
    return Decimal(str(value))


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _check_amount(title: str, printed: float, calculated: Decimal, evidence: str) -> AuditFinding | None:
    printed_value = _money(_decimal(printed))
    calculated_value = _money(calculated)
    if printed_value == calculated_value:
        return None
    return AuditFinding(
        category="calculation",
        title=title,
        detail=f"Printed: {printed_value:.2f}; recalculated: {calculated_value:.2f}.",
        evidence=evidence,
        source="calculation",
    )


def check_arithmetic(facts: AuditFacts) -> list[AuditFinding]:
    findings: list[AuditFinding] = []

    def add(finding: AuditFinding | None) -> None:
        if finding is not None:
            findings.append(finding)

    for item in facts.line_items:
        if item.quantity is not None and item.unit_price is not None and item.printed_amount is not None:
            add(_check_amount(
                f"Line amount: {item.description}", item.printed_amount,
                _decimal(item.quantity) * _decimal(item.unit_price),
                f"{item.description}: {item.quantity} × {item.unit_price}; printed amount {item.printed_amount} {item.currency or ''}".strip(),
            ))

    for section in facts.sections:
        items = [item for item in facts.line_items if item.section == section.name]
        if section.items_complete and section.printed_total is not None and items and all(
            item.printed_amount is not None and item.currency in (None, "GBP") for item in items
        ):
            add(_check_amount(
                f"Section subtotal: {section.name}", section.printed_total,
                sum((_decimal(item.printed_amount) for item in items if item.printed_amount is not None), Decimal(0)),
                f"{section.name}: {len(items)} printed line amounts compared with the printed section subtotal.",
            ))

    has_foreign_currency = any(item.currency not in (None, "GBP") for item in facts.line_items)
    if facts.subtotal_components_complete and facts.subtotal_components and facts.printed_subtotal is not None and not has_foreign_currency:
        add(_check_amount(
            "Overall subtotal", facts.printed_subtotal,
            sum((_decimal(value) for value in facts.subtotal_components), Decimal(0)),
            f"Printed subtotal components: {', '.join(str(value) for value in facts.subtotal_components)}.",
        ))

    if facts.printed_subtotal is not None and facts.vat_rate_percent is not None and facts.printed_vat is not None:
        add(_check_amount(
            "VAT calculation", facts.printed_vat,
            _decimal(facts.printed_subtotal) * _decimal(facts.vat_rate_percent) / Decimal(100),
            f"Printed subtotal {facts.printed_subtotal}; stated VAT rate {facts.vat_rate_percent}%.",
        ))

    if facts.printed_subtotal is not None and facts.printed_vat is not None and facts.printed_total is not None:
        add(_check_amount(
            "Total calculation", facts.printed_total,
            _decimal(facts.printed_subtotal) + _decimal(facts.printed_vat),
            f"Printed subtotal {facts.printed_subtotal} plus printed VAT {facts.printed_vat}.",
        ))

    if facts.printed_total is not None and findings:
        findings.append(AuditFinding(
            category="calculation", title="Total depends on inconsistent figures",
            detail="The printed total should not be treated as verified until the discrepancies above are resolved.",
            evidence=f"Printed total: {facts.printed_total:.2f}.", source="calculation",
        ))

    if facts.payment_plan_complete and facts.payment_percentages:
        total = sum((_decimal(value) for value in facts.payment_percentages), Decimal(0))
        if total != Decimal(100):
            findings.append(AuditFinding(
                category="calculation", title="Payment percentages do not add up to 100%",
                detail=f"Printed stages total {total.normalize():f}%; expected 100%.",
                evidence=f"Payment stages: {', '.join(f'{value}%' for value in facts.payment_percentages)}.",
                source="calculation",
            ))
    return findings