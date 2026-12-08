from enum import Enum

from pydantic import BaseModel, Field


class ScopeStatus(str, Enum):
    included = "included"
    missing = "missing"
    not_mentioned = "not_mentioned"
    extra_cost = "extra_cost"


class PriceVerdict(str, Enum):
    within_range = "within_range"
    looks_low = "looks_low"
    looks_high = "looks_high"
    unclear = "unclear"


class ScopeCheck(BaseModel):
    item: str = Field(description="Scope item, worded identically across every quote, e.g. 'Removal & disposal'.")
    status: ScopeStatus
    note: str | None = Field(default=None, description="Short plain-English detail, or null.")


class PriceCheck(BaseModel):
    verdict: PriceVerdict
    note: str = Field(description="One short sentence explaining the verdict, e.g. 'Looks low — items may be missing'.")


class AuditFinding(BaseModel):
    category: str = Field(description="Category, such as calculation, missing_information, conflict, vague_terms or payment.")
    title: str = Field(description="Short, specific description of the issue.")
    detail: str = Field(description="Explain the concern and what should be clarified; do not make unsupported legal claims.")
    evidence: str = Field(description="Quote the relevant wording and location, or identify what was not found.")
    source: str = Field(default="ai", description="Origin of the finding: ai or calculation.")


class AuditLineItem(BaseModel):
    description: str
    section: str = Field(description="Section name exactly matching its section total, or empty if unknown.")
    quantity: float | None = None
    unit_price: float | None = None
    printed_amount: float | None = None
    currency: str | None = Field(default=None, description="Currency of the printed amount, e.g. GBP or USD, if stated.")


class AuditSection(BaseModel):
    name: str
    printed_total: float | None = None
    items_complete: bool = Field(default=False, description="True only if every priced line in this section was extracted.")


class AuditFacts(BaseModel):
    line_items: list[AuditLineItem] = Field(default_factory=list, description="Every separately priced line, including provisional sums and contingencies; never include subtotals or totals.")
    line_items_complete: bool = Field(default=False, description="True only if all pages and all priced lines were legible and extracted.")
    sections: list[AuditSection] = Field(default_factory=list, description="Printed subtotals and their corresponding sections.")
    subtotal_components: list[float] = Field(default_factory=list, description="Printed section subtotals and other separate amounts that make up the overall subtotal, without double-counting.")
    subtotal_components_complete: bool = False
    printed_subtotal: float | None = None
    vat_rate_percent: float | None = None
    printed_vat: float | None = None
    printed_total: float | None = None
    payment_percentages: list[float] = Field(default_factory=list, description="Percentages of the total for each payment stage, not VAT or interest rates.")
    payment_plan_complete: bool = False
    vat_conflict: bool = Field(default=False, description="True if the document makes contradictory claims about whether VAT is included.")
    warranty_conflict: bool = Field(default=False, description="True if the document contains conflicting warranty terms.")


class QuoteResult(BaseModel):
    label: str = Field(description="The label given to this quote in the request: 'A', 'B', 'C'...")
    is_quote: bool = Field(description="False if the document is not a quote or estimate for property work.")
    trader_name: str | None = Field(default=None, description="Business name as written on the quote, or null.")
    quoted_total: float | None = Field(default=None, description="Total price in GBP as stated, or null if not stated.")
    vat_included: bool | None = Field(default=None, description="True/false if the quote says so, null if unclear.")
    price_check: PriceCheck
    scope: list[ScopeCheck]
    warranty: str | None = Field(default=None, description="Warranty as stated, e.g. '10 years', or null if not stated.")
    deposit_percent: float | None = Field(default=None, description="Upfront deposit as a percentage of the total, or null.")
    deposit_note: str | None = Field(default=None, description="E.g. 'higher than usual', or null.")
    questions_to_ask: list[str] = Field(description="Specific questions the homeowner should ask this trader.")
    line_item_count: int | None = Field(default=None, description="Number of separately priced line items, or null if extraction is incomplete.")
    audit_facts: AuditFacts = Field(default_factory=AuditFacts)
    audit_findings: list[AuditFinding] = Field(default_factory=list)


class PriceRange(BaseModel):
    low: float = Field(description="Bottom of the scale shown to the user, GBP.")
    typical_low: float = Field(description="Lower bound of the typical UK price range for this job, GBP.")
    typical_high: float = Field(description="Upper bound of the typical UK price range for this job, GBP.")
    high: float = Field(description="Top of the scale shown to the user, GBP.")
    basis: str = Field(description="One sentence on what the range assumes (job size, region, spec).")


class QuoteAnalysis(BaseModel):
    """What the AI returns. Kept free of server-side fields."""

    job_type: str | None = Field(default=None, description="Short job name, e.g. 'Boiler replacement', or null.")
    region: str | None = Field(default=None, description="UK region or town if the quotes state it, else null.")
    quotes: list[QuoteResult]
    price_range: PriceRange | None = Field(default=None, description="Typical UK range for this job, or null if the job is unclear.")
    overall_note: str = Field(description="Two or three plain-English sentences summarising the comparison.")


class QuoteSummaryQuote(QuoteResult):
    file_name: str


class QuoteSummaryResponse(BaseModel):
    job_type: str | None
    region: str | None
    quotes: list[QuoteSummaryQuote]
    price_range: PriceRange | None
    overall_note: str
    model: str


# --- Re-check with the user's corrections -------------------------------------------------

class CorrectableField(str, Enum):
    trader_name = "trader_name"
    quoted_total = "quoted_total"
    vat_included = "vat_included"
    deposit_percent = "deposit_percent"
    warranty = "warranty"
    scope = "scope"


class QuoteCorrection(BaseModel):
    """One value the user corrected by hand. The value itself is already in the summary."""

    label: str = Field(max_length=2)
    field: CorrectableField
    item: str | None = Field(default=None, max_length=200, description="Scope item name when field is 'scope'.")


class QuoteRecheckRequest(BaseModel):
    summary: QuoteSummaryResponse
    corrections: list[QuoteCorrection] = Field(min_length=1, max_length=100)


class RecheckedQuote(BaseModel):
    label: str = Field(description="The quote's label, e.g. 'A'.")
    price_check: PriceCheck
    questions_to_ask: list[str] = Field(description="Questions still worth asking this trader, highest value first. At most 5.")
    audit_findings: list[AuditFinding] = Field(description="Findings that still apply after the user's corrections.")


class RecheckAnalysis(BaseModel):
    """What the AI returns on a re-check: only the parts written from the figures."""

    quotes: list[RecheckedQuote]
    price_range: PriceRange | None = Field(default=None, description="Typical UK range for this job, or null if the job is unclear.")
    overall_note: str = Field(description="Two or three plain-English sentences summarising the comparison.")
