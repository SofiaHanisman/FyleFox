import unittest
from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.controllers.auth_controller import get_current_user
from app.controllers.project_controller import get_project_controller
from app.main import app
from app.schemas.auth import User
from app.services.plan_service import PLANS, get_plan_service


class _Plans:
    def __init__(self, plan_id: str) -> None:
        self.plan_id = plan_id

    def require(self, _user_id, feature):
        from app.services.plan_service import PlanRequired

        entitlements = PLANS[self.plan_id].entitlements
        if not getattr(entitlements, feature):
            raise PlanRequired("Your plan does not include this feature. Choose a higher plan to use it.")
        return entitlements


class _Controller:
    def current(self, _user_id):
        return None


class ProjectAccessTests(unittest.TestCase):
    """The homeowner project dashboard is a Project Pass feature."""

    def request_as(self, account_type: str, plan_id: str) -> int:
        user = User(id=uuid4(), email="t@example.com", account_type=account_type, created_at=datetime.now(UTC))
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_plan_service] = lambda: _Plans(plan_id)
        app.dependency_overrides[get_project_controller] = lambda: _Controller()
        try:
            return TestClient(app).get("/api/projects/current").status_code
        finally:
            app.dependency_overrides.clear()

    def test_homeowner_needs_project_pass(self):
        self.assertEqual(self.request_as("homeowner", "free"), 403)
        self.assertEqual(self.request_as("homeowner", "quote_check"), 403)
        self.assertEqual(self.request_as("homeowner", "project_pass"), 200)

    def test_landlord_access_is_unchanged(self):
        self.assertEqual(self.request_as("landlord", "free"), 200)


if __name__ == "__main__":
    unittest.main()
