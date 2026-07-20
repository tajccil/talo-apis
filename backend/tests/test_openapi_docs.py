"""Edge cases for the generated OpenAPI spec and Swagger UI.

The spec is derived from ``app.url_map``, so the interesting failures are drift
failures: a route that stops being documented, a security flag that stops
matching the decorator, an enum that stops matching its real registry, or a
module-level dict that gets mutated by serving a request.
"""
from __future__ import annotations

import pytest

from app.api import docs as docs_module
from app.api.docs import CHAT_ROLES, SERVICES, TRAVEL_MODES, build_spec


@pytest.fixture()
def spec(app):
    with app.test_request_context():
        return build_spec()


def _operations(spec):
    return [(p, m, op) for p, methods in spec["paths"].items() for m, op in methods.items()]


# --- shape ---------------------------------------------------------------
def test_docs_ui_and_spec_are_served(client):
    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/openapi.json").status_code == 200


def test_swagger_ui_points_at_the_spec(client):
    body = client.get("/api/docs").get_data(as_text=True)
    assert "/api/openapi.json" in body
    assert "swagger-ui-bundle.js" in body


def test_spec_is_openapi_31_with_bearer_and_cookie_auth(spec):
    assert spec["openapi"] == "3.1.0"
    schemes = spec["components"]["securitySchemes"]
    assert schemes["bearerAuth"] == {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    assert schemes["cookieAuth"]["in"] == "cookie"


# --- completeness --------------------------------------------------------
def test_every_registered_route_is_documented(app, spec):
    """A new blueprint route must never silently vanish from the docs."""
    documented = {
        (path, method)
        for path, methods in spec["paths"].items()
        for method in methods
    }
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        path = docs_module._openapi_path(rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            assert (path, method.lower()) in documented, f"undocumented: {method} {rule}"


def test_operation_ids_are_unique(spec):
    ids = [op["operationId"] for _, _, op in _operations(spec)]
    assert len(ids) == len(set(ids))


def test_no_duplicate_path_method_operations(spec):
    """The spec must never list the same (path, method) twice."""
    seen = set()
    for path, method, _ in _operations(spec):
        key = (path, method)
        assert key not in seen, f"duplicate operation: {method.upper()} {path}"
        seen.add(key)


# --- E2 (profiles / family / erasure) are discoverable -------------------
def test_e2_endpoints_are_documented(spec):
    """The exact symptom that started this: E2 endpoints must appear in the spec
    (they auto-appear because build_spec reads the url_map)."""
    paths = spec["paths"]
    assert set(paths["/api/profile"]) >= {"get", "put"}
    assert set(paths["/api/family-members"]) >= {"get", "post"}
    assert set(paths["/api/family-members/{member_id}"]) >= {"patch", "delete"}
    assert "delete" in paths["/api/profile/erasure"]


def test_e2_operations_grouped_by_blueprint_tag(spec):
    assert spec["paths"]["/api/profile"]["get"]["tags"] == ["profile"]
    assert spec["paths"]["/api/family-members"]["get"]["tags"] == ["family_members"]


# --- new developer endpoints ---------------------------------------------
def test_swagger_alias_is_served(client):
    r = client.get("/api/swagger")
    assert r.status_code == 200
    assert "/api/openapi.json" in r.get_data(as_text=True)


def test_docs_routes_disabled_when_api_docs_off():
    """Production safety: with ENABLE_API_DOCS off (the default outside
    development), every docs/spec/route-dump endpoint is unregistered → 404."""
    from app import create_app
    from app.config import TestConfig

    class NoDocsConfig(TestConfig):
        ENABLE_API_DOCS = False

    app = create_app(NoDocsConfig)
    c = app.test_client()
    for path in ("/api/docs", "/api/swagger", "/api/openapi.json", "/api/developer/routes"):
        assert c.get(path).status_code == 404, f"{path} should be 404 when docs are off"


def test_developer_routes_matches_the_url_map(app, client):
    """GET /api/developer/routes must list EVERY registered route, exactly."""
    registered = set()
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            registered.add((method, docs_module._openapi_path(rule)))
    data = client.get("/api/developer/routes").get_json()
    listed = {(r["method"], r["path"]) for r in data["routes"]}
    assert listed == registered
    assert data["count"] == len(registered)
    # E2 present, and auth flag surfaced.
    profile_put = next(r for r in data["routes"] if r["path"] == "/api/profile" and r["method"] == "PUT")
    assert profile_put["auth"] is True


def test_every_tag_used_has_a_description(spec):
    for tag in spec["tags"]:
        assert tag["description"], f"tag {tag['name']} has no description"


# --- path parameters -----------------------------------------------------
def test_flask_converters_become_openapi_braces():
    class _Rule:
        def __str__(self):
            return "/api/automation/workflows/<int:workflow_id>/runs"

    assert docs_module._openapi_path(_Rule()) == "/api/automation/workflows/{workflow_id}/runs"


def test_path_params_are_declared_required(spec):
    for path, _, op in _operations(spec):
        if "{" not in path:
            continue
        names = {p["name"] for p in op.get("parameters", []) if p["in"] == "path"}
        assert names, f"{path} declares no path parameters"
        for param in op.get("parameters", []):
            if param["in"] == "path":
                assert param["required"] is True


def test_overlay_query_params_do_not_clobber_path_params(spec):
    """`messages` GET declares limit/offset by hand and conversation_id by derivation."""
    op = spec["paths"]["/api/chat/conversations/{conversation_id}/messages"]["get"]
    by_loc = {}
    for param in op["parameters"]:
        by_loc.setdefault(param["in"], set()).add(param["name"])
    assert by_loc["path"] == {"conversation_id"}
    assert by_loc["query"] == {"limit", "offset"}


# --- security ------------------------------------------------------------
def test_security_flag_matches_the_login_required_decorator(app, spec):
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            rule = next(
                r
                for r in app.url_map.iter_rules()
                if docs_module._openapi_path(r) == path and method.upper() in r.methods
            )
            view = app.view_functions[rule.endpoint]
            expected = getattr(view, "__login_required__", False)
            assert ("security" in op) is expected, f"{method.upper()} {path}"


def test_secured_operations_document_a_401(spec):
    for path, method, op in _operations(spec):
        if "security" in op:
            assert "401" in op["responses"], f"{method.upper()} {path} omits 401"


def test_login_required_marker_survives_an_outer_wrapper():
    """`functools.wraps` copies __dict__, so the marker must survive stacking."""
    from functools import wraps

    from app.auth.session import login_required

    @login_required
    def view():
        return "ok"

    @wraps(view)
    def outer(*args, **kwargs):
        return view(*args, **kwargs)

    assert getattr(outer, "__login_required__", False) is True


def test_microsoft_connect_is_secured_and_documents_503(spec):
    op = spec["paths"]["/api/auth/login/microsoft"]["get"]
    assert "security" in op
    assert "503" in op["responses"]
    assert "not a sign-in endpoint" in op["description"]


# --- enums (these render as dropdowns in Swagger UI) ---------------------
def test_service_enum_matches_the_real_registry():
    from app.integrations.core import scope_registry

    assert sorted(SERVICES) == sorted(s.key for s in scope_registry.list_services())


def test_chat_role_enum_matches_the_model():
    from app.models.chat_message import ROLE_ASSISTANT, ROLE_USER

    assert sorted(CHAT_ROLES) == sorted([ROLE_USER, ROLE_ASSISTANT])


def test_service_path_param_renders_as_a_dropdown(spec):
    op = spec["paths"]["/api/connections/{service}/capabilities"]["get"]
    service = next(p for p in op["parameters"] if p["name"] == "service")
    assert service["schema"]["enum"] == SERVICES


def test_chat_role_body_field_renders_as_a_dropdown(spec):
    op = spec["paths"]["/api/chat/conversations/{conversation_id}/messages"]["post"]
    schema = op["requestBody"]["content"]["application/json"]["schema"]
    assert schema["properties"]["role"]["enum"] == CHAT_ROLES
    assert schema["required"] == ["role"]


def test_travel_mode_renders_as_a_dropdown(spec):
    for path in ("/api/maps/directions", "/api/maps/distance-matrix"):
        schema = spec["paths"][path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert schema["properties"]["travel_mode"]["enum"] == TRAVEL_MODES


# --- request bodies ------------------------------------------------------
def test_reset_password_documents_new_password_not_password(spec):
    """The route reads `new_password`; documenting `password` would mislead callers."""
    schema = spec["paths"]["/api/auth/reset-password"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert "new_password" in schema["properties"]
    assert "password" not in schema["properties"]


def test_password_minlength_matches_the_service_constant(spec):
    """Guard the 8-vs-12 drift: the documented minLength for register/reset MUST
    track password_service.MIN_PASSWORD_LENGTH, the real validation source."""
    from app.auth.password_service import MIN_PASSWORD_LENGTH

    register = spec["paths"]["/api/auth/register"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["properties"]["password"]
    reset = spec["paths"]["/api/auth/reset-password"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["properties"]["new_password"]
    assert register["minLength"] == MIN_PASSWORD_LENGTH
    assert reset["minLength"] == MIN_PASSWORD_LENGTH


def test_attachment_upload_is_multipart_not_json(spec):
    body = spec["paths"]["/api/chat/attachments"]["post"]["requestBody"]
    assert "multipart/form-data" in body["content"]
    assert body["content"]["multipart/form-data"]["schema"]["properties"]["file"]["format"] == "binary"


def test_every_post_and_patch_route_declares_a_body_or_is_deliberate(spec):
    """Bodyless POSTs are legitimate but rare; pin them so new ones are noticed."""
    bodyless = {
        (p, m)
        for p, m, op in _operations(spec)
        if m in ("post", "patch") and "requestBody" not in op
    }
    assert bodyless == {
        ("/api/auth/logout", "post"),
        ("/api/connections/account/revoke", "post"),
        ("/api/connections/{service}/disconnect", "post"),
        ("/api/automation/workflows/{workflow_id}/run", "post"),
        ("/api/automation/orchestrate/{run_id}/continue", "post"),
        ("/api/suggestions/{suggestion_id}/view", "post"),
        ("/api/suggestions/{suggestion_id}/accept", "post"),
        ("/api/suggestions/{suggestion_id}/dismiss", "post"),
        ("/api/suggestions/{suggestion_id}/expire", "post"),
        ("/api/suggestions/{suggestion_id}/archive", "post"),
        ("/api/suggestions/{suggestion_id}/complete", "post"),
        ("/api/suggestions/generate", "post"),
        # Checkout is deliberately body-less: auth via session, idempotency via the
        # Idempotency-Key header (US-E7-API-2).
        ("/api/billing/checkout", "post"),
    }


# --- purity --------------------------------------------------------------
def test_building_the_spec_twice_is_stable(app):
    """Regression: an earlier version popped keys out of the module-level _OVERLAY."""
    with app.test_request_context():
        first = build_spec()
    with app.test_request_context():
        second = build_spec()
    assert first == second


def test_serving_the_spec_does_not_mutate_the_overlay(client):
    import copy

    before = copy.deepcopy(docs_module._OVERLAY)
    client.get("/api/openapi.json")
    client.get("/api/openapi.json")
    assert docs_module._OVERLAY == before


# --- feature flag --------------------------------------------------------
def test_disabling_the_flag_removes_both_routes():
    from app import create_app
    from conftest import ConftestConfig

    class NoDocs(ConftestConfig):
        ENABLE_API_DOCS = False

    application = create_app(NoDocs)
    with application.app_context():
        client = application.test_client()
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/openapi.json").status_code == 404


# --- dev login harness ---------------------------------------------------
def test_dev_login_page_is_off_by_default(client):
    """ENABLE_DEV_LOGIN_PAGE defaults to False; the harness mints session tokens."""
    assert client.get("/api/dev/login").status_code == 404


def test_dev_login_page_serves_when_enabled():
    from app import create_app
    from conftest import ConftestConfig

    class WithDevPage(ConftestConfig):
        ENABLE_DEV_LOGIN_PAGE = True

    application = create_app(WithDevPage)
    with application.app_context():
        response = application.test_client().get("/api/dev/login")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert "/api/auth/login/microsoft" in body
        assert "return_to" in body
