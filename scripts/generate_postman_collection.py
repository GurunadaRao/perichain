"""Generates Postman import files for the PeriChain API.

Run: python scripts/generate_postman_collection.py
Outputs:
  postman/PeriChain-Auth.postman_collection.json
  postman/PeriChain-Local.postman_environment.json
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "postman"

BASE = "{{baseUrl}}"
PREFIX = f"{BASE}/api/v1/auth"
CATALOG_PREFIX = f"{BASE}/api/v1/catalog"

NOAUTH = {"type": "noauth"}

COLLECTION_VARIABLES = [
    ("baseUrl", "http://localhost:8000"),
    ("correlationId", ""),
    ("testEmail", "postman@example.com"),
    ("accessToken", ""),
    ("refreshToken", ""),
    ("userId", ""),
    ("tenantId", ""),
    ("phoneChallengeId", ""),
    ("phoneCode", ""),
    ("emailChallengeId", ""),
    ("emailCode", ""),
]


def _script(source: str) -> dict[str, object]:
    return {"type": "text/javascript", "exec": [line for line in source.strip().splitlines()]}


def _request(
    name: str,
    method: str,
    url: str,
    *,
    body: dict[str, object] | None = None,
    auth: dict[str, object] | None = None,
    prerequest: str | None = None,
    tests: str | None = None,
    description: str = "",
) -> dict[str, object]:
    headers = [{"key": "X-Correlation-ID", "value": "{{correlationId}}"}]
    if body is not None:
        headers.append({"key": "Content-Type", "value": "application/json"})

    request: dict[str, object] = {
        "method": method,
        "header": headers,
        "url": {"raw": url},
        "description": description,
    }
    if body is not None:
        request["body"] = {
            "mode": "raw",
            "raw": json.dumps(body, indent=2),
            "options": {"raw": {"language": "json"}},
        }
    if auth is not None:
        request["auth"] = auth

    item: dict[str, object] = {"name": name, "request": request, "response": []}
    events: list[dict[str, object]] = []
    if prerequest:
        events.append({"listen": "prerequest", "script": _script(prerequest)})
    if tests:
        events.append({"listen": "test", "script": _script(tests)})
    if events:
        item["event"] = events
    return item


def _folder(name: str, description: str, items: list[dict[str, object]]) -> dict[str, object]:
    return {"name": name, "description": description, "item": items}


def build_collection() -> dict[str, object]:
    health = _folder(
        "00 - Health & Observability",
        "Liveness, deep readiness and Prometheus metrics. No authentication required.",
        [
            _request(
                "GET /healthz",
                "GET",
                f"{BASE}/healthz",
                auth=NOAUTH,
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("liveness payload", () => {
    const body = pm.response.json();
    pm.expect(body.status).to.eql("ok");
    pm.expect(body.app).to.eql("PeriChain");
});
pm.test("correlation header echoed", () => pm.response.to.have.header("X-Correlation-ID"));
""",
            ),
            _request(
                "GET /readyz",
                "GET",
                f"{BASE}/readyz",
                auth=NOAUTH,
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("all components ready", () => {
    const body = pm.response.json();
    pm.expect(body.status).to.eql("ready");
});
""",
            ),
            _request(
                "GET /metrics",
                "GET",
                f"{BASE}/metrics",
                auth=NOAUTH,
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("RED metrics present", () => {
    pm.expect(pm.response.text()).to.include("perichain_http_requests_total");
});
""",
            ),
        ],
    )

    registration = _folder(
        "01 - Registration & Tokens",
        "Creates a unique tenant/user per run, then issues and rotates tokens. Run this folder first.",
        [
            _request(
                "POST /auth/register (unique user)",
                "POST",
                f"{PREFIX}/register",
                body={
                    "tenant_name": "Postman Test Farm",
                    "full_name": "Postman Tester",
                    "email": "{{testEmail}}",
                    "password": "StrongPassword!234",
                    "phone_number": "+919876543210",
                    "country": "IN",
                    "role": "FARMER",
                },
                auth=NOAUTH,
                prerequest="""
pm.collectionVariables.set("testEmail", "postman+" + Date.now() + "@example.com");
""",
                tests="""
pm.test("201 Created", () => pm.response.to.have.status(201));
pm.test("pending verification", () => {
    const body = pm.response.json();
    pm.expect(body.status).to.eql("PENDING_VERIFICATION");
    pm.expect(body.email).to.eql(pm.collectionVariables.get("testEmail"));
});
""",
                description="Self-registration is limited to tenant-member roles. Each run uses a fresh email.",
            ),
            _request(
                "POST /auth/login",
                "POST",
                f"{PREFIX}/login",
                body={"email": "{{testEmail}}", "password": "StrongPassword!234"},
                auth=NOAUTH,
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
if (pm.response.code === 200) {
    const body = pm.response.json();
    pm.collectionVariables.set("accessToken", body.access_token);
    pm.collectionVariables.set("refreshToken", body.refresh_token);
    pm.collectionVariables.set("userId", body.user.user_id);
    pm.collectionVariables.set("tenantId", body.user.tenant_id);
    pm.test("access token issued", () => pm.expect(body.access_token).to.be.a("string"));
}
""",
                description="Captures access token, refresh token, user ID and tenant ID for later requests.",
            ),
            _request(
                "POST /auth/refresh",
                "POST",
                f"{PREFIX}/refresh",
                body={"refresh_token": "{{refreshToken}}"},
                auth=NOAUTH,
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
if (pm.response.code === 200) {
    const body = pm.response.json();
    pm.collectionVariables.set("accessToken", body.access_token);
    pm.collectionVariables.set("refreshToken", body.refresh_token);
    pm.test("token rotated", () => pm.expect(body.refresh_token).to.be.a("string"));
}
""",
                description="Rotates refresh token. Replaying the old token revokes the whole family.",
            ),
        ],
    )

    otp = _folder(
        "02 - OTP Verification",
        "Verifies PHONE then EMAIL. In development the send response includes dev_code.",
        [
            _request(
                "POST /auth/otp/send (PHONE)",
                "POST",
                f"{PREFIX}/otp/send",
                body={"channel": "PHONE"},
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
if (pm.response.code === 200) {
    const body = pm.response.json();
    pm.collectionVariables.set("phoneChallengeId", body.challenge_id);
    pm.collectionVariables.set("phoneCode", body.dev_code || "");
    pm.test("dev code available", () => pm.expect(body.dev_code, "APP_DEBUG must be true").to.be.a("string"));
}
""",
            ),
            _request(
                "POST /auth/otp/verify (PHONE)",
                "POST",
                f"{PREFIX}/otp/verify",
                body={"challenge_id": "{{phoneChallengeId}}", "code": "{{phoneCode}}"},
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("phone verified, email still pending", () => {
    const body = pm.response.json();
    pm.expect(body.is_phone_verified).to.eql(true);
    pm.expect(body.can_transact).to.eql(false);
});
""",
            ),
            _request(
                "POST /auth/otp/send (EMAIL)",
                "POST",
                f"{PREFIX}/otp/send",
                body={"channel": "EMAIL"},
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
if (pm.response.code === 200) {
    const body = pm.response.json();
    pm.collectionVariables.set("emailChallengeId", body.challenge_id);
    pm.collectionVariables.set("emailCode", body.dev_code || "");
    pm.test("dev code available", () => pm.expect(body.dev_code, "APP_DEBUG must be true").to.be.a("string"));
}
""",
            ),
            _request(
                "POST /auth/otp/verify (EMAIL)",
                "POST",
                f"{PREFIX}/otp/verify",
                body={"challenge_id": "{{emailChallengeId}}", "code": "{{emailCode}}"},
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("fully transactable", () => {
    const body = pm.response.json();
    pm.expect(body.is_email_verified).to.eql(true);
    pm.expect(body.can_transact).to.eql(true);
});
""",
            ),
        ],
    )

    profile = _folder(
        "03 - Profile, Users & RBAC",
        "Protected endpoints. A FARMER token can read profiles but must be denied admin tenant listing.",
        [
            _request(
                "GET /auth/me",
                "GET",
                f"{PREFIX}/me",
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("verified profile", () => {
    const body = pm.response.json();
    pm.expect(body.user_id).to.eql(pm.collectionVariables.get("userId"));
    pm.expect(body.can_transact).to.eql(true);
});
""",
            ),
            _request(
                "GET /auth/users",
                "GET",
                f"{PREFIX}/users?page=1&page_size=20",
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("same-tenant users only", () => {
    const body = pm.response.json();
    pm.expect(body.items.length).to.be.above(0);
    body.items.forEach((user) => pm.expect(user.tenant_id).to.eql(pm.collectionVariables.get("tenantId")));
});
""",
            ),
            _request(
                "GET /auth/users/{userId}",
                "GET",
                f"{PREFIX}/users/{{{{userId}}}}",
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("correct user", () => pm.expect(pm.response.json().user_id).to.eql(pm.collectionVariables.get("userId")));
""",
            ),
            _request(
                "GET /auth/admin/tenants (expect 403)",
                "GET",
                f"{PREFIX}/admin/tenants?page=1&page_size=20",
                tests="""
pm.test("403 Forbidden", () => pm.response.to.have.status(403));
pm.test("permission denied envelope", () => {
    const body = pm.response.json();
    pm.expect(body.error.code).to.eql("PERMISSION_DENIED");
    pm.expect(body.error.correlation_id).to.be.a("string");
});
""",
                description="Negative RBAC check: FARMER lacks TENANTS_READ.",
            ),
            _request(
                "GET /auth/me without token (expect 401)",
                "GET",
                f"{PREFIX}/me",
                auth=NOAUTH,
                tests="""
pm.test("401 Unauthorized", () => pm.response.to.have.status(401));
pm.test("bearer challenge", () => pm.response.to.have.header("WWW-Authenticate", "Bearer"));
pm.test("standard envelope", () => pm.expect(pm.response.json().error.code).to.eql("UNAUTHENTICATED"));
""",
            ),
        ],
    )

    matching = _folder(
        "04 - Decision Engine & Matching",
        "Phase 2 geospatial scoring. Requires at least one VERIFIED row in the match_candidates read model; public candidates from other tenants are intentionally visible.",
        [
            _request(
                "POST /catalog/match-demand",
                "POST",
                f"{CATALOG_PREFIX}/match-demand",
                body={
                    "product_category": "strawberry",
                    "quantity_kg": 100.0,
                    "country": "IN",
                    "latitude": 16.5388,
                    "longitude": 81.7411,
                    "interest_vector": [1.0, 0.0],
                    "max_distance_km": 100.0,
                    "limit": 10,
                },
                tests="""
pm.test("200 OK", () => pm.response.to.have.status(200));
pm.test("request tenant echoed, candidates projected only", () => {
    const body = pm.response.json();
    pm.expect(body.tenant_id).to.eql(pm.collectionVariables.get("tenantId"));
    pm.expect(body.product_category).to.eql("STRAWBERRY");
    pm.expect(body.evaluated_count).to.be.a("number");
    pm.expect(body.items).to.be.an("array");
    body.items.forEach((item) => {
        ["profile_id", "legal_name", "country", "verification_status", "available_kg",
         "distance_km", "s_geo", "s_nat", "s_int", "s_total", "factors"]
            .forEach((field) => pm.expect(item).to.have.property(field));
        pm.expect(item).to.not.have.property("tenant_id");
        pm.expect(item.s_total).to.be.within(-1, 1);
        pm.expect(item.factors).to.be.an("array");
    });
    for (let i = 1; i < body.items.length; i++) {
        pm.expect(body.items[i - 1].s_total).to.be.at.least(body.items[i].s_total);
    }
});
""",
                description="Research equations 1-5: Haversine proximity, jurisdiction and cosine affinity with a transparent factor breakdown.",
            ),
            _request(
                "POST /catalog/match-demand without token (expect 401)",
                "POST",
                f"{CATALOG_PREFIX}/match-demand",
                body={"product_category": "strawberry"},
                auth=NOAUTH,
                tests="""
pm.test("401 Unauthorized", () => pm.response.to.have.status(401));
pm.test("standard envelope", () => pm.expect(pm.response.json().error.code).to.eql("UNAUTHENTICATED"));
""",
            ),
            _request(
                "POST /catalog/match-demand invalid vector (expect 422)",
                "POST",
                f"{CATALOG_PREFIX}/match-demand",
                body={
                    "product_category": "strawberry",
                    "quantity_kg": 100.0,
                    "country": "IN",
                    "latitude": 16.5388,
                    "longitude": 81.7411,
                    "interest_vector": ["not-a-number"],
                },
                tests="""
pm.test("422 Unprocessable Content", () => pm.response.to.have.status(422));
pm.test("field-level validation detail", () => {
    const body = pm.response.json();
    pm.expect(body.error.code).to.eql("VALIDATION_ERROR");
    pm.expect(body.error.details.some((detail) => detail.field.startsWith("interest_vector"))).to.eql(true);
});
""",
            ),
        ],
    )

    cleanup = _folder(
        "05 - Session Cleanup",
        "Run last: revokes the current refresh token and access token jti.",
        [
            _request(
                "POST /auth/logout",
                "POST",
                f"{PREFIX}/logout",
                body={"refresh_token": "{{refreshToken}}"},
                tests="""
pm.test("204 No Content", () => pm.response.to.have.status(204));
pm.test("empty body", () => pm.expect(pm.response.text()).to.eql(""));
""",
            ),
            _request(
                "GET /auth/me after logout (expect 401)",
                "GET",
                f"{PREFIX}/me",
                tests="""
pm.test("401 Unauthorized", () => pm.response.to.have.status(401));
pm.test("token revoked", () => pm.expect(pm.response.json().error.code).to.eql("TOKEN_REVOKED"));
""",
            ),
        ],
    )

    collection: dict[str, object] = {
        "info": {
            "_postman_id": str(uuid.uuid4()),
            "name": "PeriChain API",
            "description": (
                "End-to-end identity, access and decision-engine testing for PeriChain. "
                "Run folders in order: 01 Registration & Tokens -> 02 OTP Verification -> "
                "03 Profile, Users & RBAC -> 04 Decision Engine & Matching -> 05 Session Cleanup. "
                "Tokens and OTP codes are captured automatically into collection variables."
            ),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "auth": {
            "type": "bearer",
            "bearer": [{"key": "token", "value": "{{accessToken}}", "type": "string"}],
        },
        "event": [
            {
                "listen": "prerequest",
                "script": _script('pm.collectionVariables.set("correlationId", pm.variables.replaceIn("{{$guid}}"));'),
            }
        ],
        "variable": [
            {"key": key, "value": value, "type": "string"} for key, value in COLLECTION_VARIABLES
        ],
        "item": [health, registration, otp, profile, matching, cleanup],
    }
    return collection


def build_environment() -> dict[str, object]:
    return {
        "id": str(uuid.uuid4()),
        "name": "PeriChain Local",
        "values": [
            {"key": "baseUrl", "value": "http://localhost:8000", "type": "default", "enabled": True},
        ],
        "_postman_variable_scope": "environment",
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = {
        "PeriChain-Auth.postman_collection.json": build_collection(),
        "PeriChain-Local.postman_environment.json": build_environment(),
    }
    for filename, payload in files.items():
        path = OUT_DIR / filename
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
