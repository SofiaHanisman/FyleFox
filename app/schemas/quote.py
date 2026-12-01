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
    line_item_count: int = Field(description="Number of priced line items on the quote (0 if it is a single lump sum).")


class PriceRange(BaseModel):
    low: float = Field(description="Bottom of the scale shown to the user, GBP.")
    typical_low: float = Field(description="Lower bound of the typical UK price range for this job, GBP.")
    typical_high: float = Field(description="Upper bound of the typical UK price range for this job, GBP.")
    high: float = Field(description="Top of the scale shown to the user, GBP.")
    basis: str = Field(description="One sentence on what the range assumes (job size, region, spec).")


class QuoteAnalysis(BaseModel):
    """What Claude returns. Kept free of server-side fields."""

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
