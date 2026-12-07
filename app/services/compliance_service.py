import csv
import io
from datetime import date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends

from app.repositories.compliance_repository import ComplianceRepository, get_compliance_repository
from app.schemas.compliance import (
    Certificate, CertificateCreate, ExpenseLine, ExpenseReport, RepairEvent, RepairReport, RepairReportCreate,
    RepairStatusUpdate, TraderScorecard,
)
from app.services.landlord_service import tax_year_start
from app.services.plan_service import PlanService, get_plan_service

# Default days to respond; there is no per-landlord override yet.
RESPONSE_DAYS = {"emergency": 1, "urgent": 3, "routine": 14}


class RecordNotFound(ValueError):
    pass


def _spreadsheet_safe(value: object) -> object:
    # Stops spreadsheet apps evaluating user-entered text as a formula.
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


class ComplianceService:
    def __init__(self, repository: ComplianceRepository, plans: PlanService) -> None:
        self.repository = repository
        self.plans = plans

    def _property(self, owner_id: UUID, property_id: UUID) -> None:
        if not self.repository.property_owned(owner_id, property_id):
            raise RecordNotFound("Property not found.")

    def certificates(self, owner_id: UUID) -> list[Certificate]:
        self.plans.require(owner_id, "certificate_reminders")
        today = datetime.now(ZoneInfo("Europe/London")).date()
        result = []
        for row in self.repository.certificates(owner_id):
            expires = row["expires_on"]
            status = ("no_expiry" if expires is None else "expired" if expires < today
                      else "due_soon" if expires <= today + timedelta(days=row["remind_days_before"]) else "valid")
            result.append(Certificate(**row, status=status))
        return result

    def add_certificate(self, owner_id: UUID, data: CertificateCreate) -> list[Certificate]:
        self.plans.require(owner_id, "certificate_reminders")
        self._property(owner_id, data.property_id)
        self.repository.add_certificate(data)
        return self.certificates(owner_id)

    def delete_certificate(self, owner_id: UUID, certificate_id: UUID) -> list[Certificate]:
        self.plans.require(owner_id, "certificate_reminders")
        if not self.repository.delete_certificate(owner_id, certificate_id):
            raise RecordNotFound("Certificate not found.")
        return self.certificates(owner_id)

    def repair_reports(self, owner_id: UUID) -> list[RepairReport]:
        self.plans.require(owner_id, "compliance_hub")
        reports, events = self.repository.repair_reports(owner_id)
        now = datetime.now(ZoneInfo("UTC"))
        return [RepairReport(
            **report,
            overdue=report["status"] != "closed" and report["respond_by"] is not None and report["respond_by"] < now,
            events=[RepairEvent(**event) for event in events if event["report_id"] == report["id"]],
        ) for report in reports]

    def add_repair_report(self, owner_id: UUID, data: RepairReportCreate) -> list[RepairReport]:
        self.plans.require(owner_id, "compliance_hub")
        self._property(owner_id, data.property_id)
        self.repository.add_repair_report(data, RESPONSE_DAYS[data.urgency])
        return self.repair_reports(owner_id)

    def update_repair_status(self, owner_id: UUID, report_id: UUID, data: RepairStatusUpdate) -> list[RepairReport]:
        self.plans.require(owner_id, "compliance_hub")
        if not self.repository.report_owned(owner_id, report_id):
            raise RecordNotFound("Repair report not found.")
        self.repository.set_report_status(report_id, data.status)
        self.repository.add_event(report_id, data.status, data.note)
        return self.repair_reports(owner_id)

    def expenses(self, owner_id: UUID, start_year: int | None = None) -> ExpenseReport:
        self.plans.require(owner_id, "expense_export")
        today = datetime.now(ZoneInfo("Europe/London")).date()
        starts_on = date(start_year, 4, 6) if start_year else tax_year_start(today)
        ends_on = date(starts_on.year + 1, 4, 5)
        lines = [ExpenseLine(**row) for row in self.repository.expenses(owner_id, starts_on, ends_on)]
        by_category: dict[str, int] = {}
        for line in lines:
            if line.category_confirmed and line.tax_category:
                by_category[line.tax_category] = by_category.get(line.tax_category, 0) + line.amount_pence
        total = sum(line.amount_pence for line in lines)
        return ExpenseReport(
            tax_year=f"{starts_on.year}/{str(starts_on.year + 1)[-2:]}", starts_on=starts_on, ends_on=ends_on,
            total_pence=total, confirmed_by_category=by_category, unconfirmed_pence=total - sum(by_category.values()),
            lines=lines,
        )

    def expenses_csv(self, owner_id: UUID, start_year: int | None = None) -> str:
        report = self.expenses(owner_id, start_year)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Date", "Property", "Job", "Trader", "Payment type", "Amount (GBP)", "Category", "Category confirmed"])
        for line in report.lines:
            writer.writerow([_spreadsheet_safe(value) for value in (
                line.paid_on.isoformat(), line.property or "", line.job_title, line.trader_name or "", line.kind,
                f"{line.amount_pence / 100:.2f}", line.tax_category or "", "yes" if line.category_confirmed else "no")])
        return out.getvalue()

    def set_job_category(self, owner_id: UUID, job_id: UUID, category: str, start_year: int | None = None) -> ExpenseReport:
        self.plans.require(owner_id, "compliance_hub")
        if not self.repository.set_job_category(owner_id, job_id, category):
            raise RecordNotFound("Job not found.")
        return self.expenses(owner_id, start_year)

    def scorecards(self, owner_id: UUID) -> list[TraderScorecard]:
        self.plans.require(owner_id, "compliance_hub")
        return [TraderScorecard(**row) for row in self.repository.scorecards(owner_id)]


def get_compliance_service(repository: ComplianceRepository = Depends(get_compliance_repository),
                           plans: PlanService = Depends(get_plan_service)) -> ComplianceService:
    return ComplianceService(repository, plans)
