from datetime import date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends

from app.repositories.landlord_repository import LandlordRepository, get_landlord_repository
from app.schemas.landlord import LandlordAction, LandlordOverview, PropertyCreate, PropertySummary
from app.schemas.project import Reminder
from app.services.plan_service import PlanRequired, PlanService, get_plan_service
from app.services.project_service import ProjectService, get_project_service


def tax_year_start(today: date) -> date:
    year = today.year if today >= date(today.year, 4, 6) else today.year - 1
    return date(year, 4, 6)


class LandlordService:
    def __init__(self, repository: LandlordRepository, projects: ProjectService, plans: PlanService) -> None:
        self.repository = repository
        self.projects = projects
        self.plans = plans

    def overview(self, owner_id: UUID) -> LandlordOverview:
        today = datetime.now(ZoneInfo("Europe/London")).date()
        tax_start = tax_year_start(today)
        payments = self.repository.payment_totals(owner_id, tax_start, today)
        properties = [PropertySummary(
            **{key: row[key] for key in ("id", "property_type", "bedrooms", "open_jobs", "spend_pence", "repair_spend_pence")},
            address=", ".join(value for value in (row["address_line1"], row["address_line2"], row["town"], row["postcode"]) if value),
        ) for row in self.repository.properties(owner_id, tax_start, today)]
        projects = [self.projects.get(owner_id, row["id"]) for row in self.repository.project_ids(owner_id)]
        certificates = self.repository.certificates(owner_id)
        reports = self.repository.repair_reports(owner_id)
        events = [Reminder(id=f"reminder:{row['id']}", title=f"{row['title']} · {row['address']}" if row["address"] else row["title"],
                           due=row["due_on"].isoformat() if row["due_on"] else None)
                  for row in self.repository.reminders(owner_id)]
        actions = [LandlordAction(id=f"action:{row['id']}", title=row["title"], detail=row["detail"], project_id=row["project_id"])
                   for row in self.repository.actions(owner_id)]
        for project in projects:
            if project.completion_due_on:
                events.append(Reminder(id=f"deadline:{project.id}", title=f"Project deadline · {project.title} · {project.location or 'Property not set'}",
                                       due=project.completion_due_on.isoformat()))
            if project.status in ("paid", "closed", "cancelled"):
                continue
            for invoice in project.invoices:
                if invoice.status not in ("paid", "approved"):
                    actions.append(LandlordAction(id=f"invoice:{invoice.id}", title=f"Review invoice · {project.title}",
                                                 detail=f"{project.location or 'Property not set'} · {len(invoice.analysis.findings)} issues to review",
                                                 project_id=project.id))
                    if invoice.analysis.due_on:
                        events.append(Reminder(id=f"invoice:{invoice.id}", title=f"Invoice due · {project.title} · {project.location or 'Property not set'}",
                                               due=invoice.analysis.due_on.isoformat()))
        for certificate in certificates:
            if certificate["expires_on"]:
                events.append(Reminder(id=f"certificate:{certificate['id']}", title=f"{certificate['cert_type'].replace('_', ' ').upper()} expires · {certificate['address']}",
                                       due=certificate["expires_on"].isoformat()))
        for report in reports:
            events.append(Reminder(id=f"repair:{report['id']}", title=f"Repair response due · {report['address']}",
                                   due=report["respond_by"].astimezone(ZoneInfo("Europe/London")).date().isoformat()))
        return LandlordOverview(
            properties=properties, projects=projects, traders=self.repository.traders(owner_id), certificates=certificates,
            events=events, actions=actions, tax_year=f"{tax_start.year}/{str(tax_start.year + 1)[-2:]}", tax_year_starts_on=tax_start,
            paid_this_tax_year_pence=payments["paid_pence"],
            repair_spend_pence=payments["repair_spend_pence"],
            open_jobs=sum(project.status not in ("paid", "closed", "cancelled") for project in projects),
            certificates_due=sum(item["expires_on"] is not None and item["expires_on"] <= today + timedelta(days=30) for item in certificates),
            repair_timers=len(reports),
            properties_below_epc_c=len({item["property_id"] for item in certificates if item["cert_type"] == "epc" and item["epc_rating"] in ("D", "E", "F", "G")}),
        )

    def create_property(self, owner_id: UUID, data: PropertyCreate) -> LandlordOverview:
        limit = self.plans.current(owner_id).entitlements.max_properties
        if limit is not None and self.repository.property_count(owner_id) >= limit:
            raise PlanRequired(f"Your plan allows up to {limit} {'property' if limit == 1 else 'properties'}. Upgrade to add more.")
        self.repository.create_property(owner_id, data)
        return self.overview(owner_id)


def get_landlord_service(repository: LandlordRepository = Depends(get_landlord_repository),
                         projects: ProjectService = Depends(get_project_service),
                         plans: PlanService = Depends(get_plan_service)) -> LandlordService:
    return LandlordService(repository, projects, plans)