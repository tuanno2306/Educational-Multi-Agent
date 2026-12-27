import unittest

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.auth import authenticated_user, require_admin
from app.main import create_app
from tests.auth_helpers import signed_in

PUBLIC_ROUTES = {
    ("GET", "/api/live"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
}


def _iter_api_routes(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "effective_route_contexts"):
            for ctx in route.effective_route_contexts():
                if getattr(ctx, "dependant", None) is not None and ctx.methods:
                    yield ctx
        elif hasattr(route, "routes"):
            yield from _iter_api_routes(route.routes)


def _collect_dependency_calls(dependant) -> set:
    calls = set()
    if dependant is None:
        return calls
    if dependant.call is not None:
        calls.add(dependant.call)
    for sub in dependant.dependencies:
        calls.update(_collect_dependency_calls(sub))
    return calls


class RouteProtectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = create_app()
        cls.route_deps: dict[tuple[str, str], set] = {}
        for route in _iter_api_routes(cls.app.routes):
            deps = _collect_dependency_calls(route.dependant)
            for method in route.methods:
                if method in {"HEAD", "OPTIONS"}:
                    continue
                cls.route_deps[(method, route.path)] = deps

    def test_every_api_route_requires_auth_except_exact_public_set(self):
        self.assertGreater(len(self.route_deps), 25)
        unprotected = {
            key
            for key, deps in self.route_deps.items()
            if authenticated_user not in deps
        }
        self.assertEqual(unprotected, PUBLIC_ROUTES)

    def test_admin_only_routes_are_health_and_vector_endpoints(self):
        admin_routes = {
            key for key, deps in self.route_deps.items() if require_admin in deps
        }
        expected_admin = {
            key
            for key in self.route_deps
            if key[1] == "/api/health"
            or key[1].startswith("/api/vector/")
            or key[1].startswith("/api/admin/")
        }
        self.assertIn(("GET", "/api/health"), expected_admin)
        self.assertGreaterEqual(
            sum(1 for _, path in expected_admin if path.startswith("/api/vector/")),
            5,
        )
        self.assertGreaterEqual(
            sum(1 for _, path in expected_admin if path.startswith("/api/admin/")),
            4,
        )
        self.assertEqual(admin_routes, expected_admin)

    def test_unauthenticated_requests_return_401_and_roles_enforced(self):
        client = TestClient(self.app)

        self.assertEqual(client.get("/api/live").status_code, 200)

        for method, path in (
            ("GET", "/api/health"),
            ("GET", "/api/auth/me"),
            ("GET", "/api/classrooms"),
            ("GET", "/api/documents"),
            ("GET", "/api/vector/status"),
            ("GET", "/api/student/assignments"),
        ):
            with self.subTest(method=method, path=path):
                resp = client.request(method, path)
                self.assertEqual(resp.status_code, 401)

        with signed_in(self.app, role="teacher"):
            self.assertEqual(client.get("/api/health").status_code, 403)
            self.assertEqual(client.get("/api/vector/status").status_code, 403)
            self.assertEqual(client.get("/api/admin/users").status_code, 403)
            self.assertEqual(client.get("/api/student/assignments").status_code, 403)

        with signed_in(self.app, role="student"):
            self.assertEqual(client.get("/api/classrooms").status_code, 403)
