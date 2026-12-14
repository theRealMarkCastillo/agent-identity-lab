#!/usr/bin/env python3
"""Idempotent provisioner for the agents-prod realm in local Keycloak."""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from jwt_helper import ROOT, load_env

BASE = "https://localhost:8443"
REALM = "agents-prod"
CTX = ssl.create_default_context(cafile=str(ROOT / "certs/ca.crt"))


def call(method, path, token=None, body=None, form=None):
    data, headers = None, {}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=CTX, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {raw}") from e


def ensure_client(token, client_id, payload):
    _, found = call("GET", f"/admin/realms/{REALM}/clients?clientId={client_id}", token)
    if found:
        uid = found[0]["id"]
        call("PUT", f"/admin/realms/{REALM}/clients/{uid}", token, payload)
        return uid
    call("POST", f"/admin/realms/{REALM}/clients", token, payload)
    _, found = call("GET", f"/admin/realms/{REALM}/clients?clientId={client_id}", token)
    return found[0]["id"]


def ensure_scope(token, name, protocol_mappers):
    _, scopes = call("GET", f"/admin/realms/{REALM}/client-scopes", token)
    existing = next((s for s in scopes if s["name"] == name), None)
    if existing:
        return existing["id"]
    call("POST", f"/admin/realms/{REALM}/client-scopes", token, {
        "name": name,
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "false"},
        "protocolMappers": protocol_mappers,
    })
    _, scopes = call("GET", f"/admin/realms/{REALM}/client-scopes", token)
    return next(s["id"] for s in scopes if s["name"] == name)


def ensure_mapper(token, client_uid, mapper_payload):
    _, mappers = call("GET", f"/admin/realms/{REALM}/clients/{client_uid}/protocol-mappers/models", token)
    if not any(m["name"] == mapper_payload["name"] for m in mappers):
        call("POST", f"/admin/realms/{REALM}/clients/{client_uid}/protocol-mappers/models", token, mapper_payload)


def main():
    env = load_env()
    _, tok = call("POST", "/realms/master/protocol/openid-connect/token", form={
        "grant_type": "password",
        "client_id": "admin-cli",
        "username": "admin",
        "password": env["KC_ADMIN_PASSWORD"],
    })
    t = tok["access_token"]

    # 1. Create agents-prod realm
    _, realms = call("GET", "/admin/realms", t)
    if not any(r["realm"] == REALM for r in realms):
        call("POST", "/admin/realms", t, {
            "realm": REALM,
            "enabled": True,
            "accessTokenLifespan": 300,
        })
        print(f"Created realm {REALM}")

    # 2. Shared client scopes
    agent_id_scope = ensure_scope(t, "agent-identity", [
        {
            "name": "agent-id-attr", "protocol": "openid-connect",
            "protocolMapper": "oidc-usermodel-attribute-mapper",
            "config": {"user.attribute": "agent_id", "claim.name": "agent_id", "jsonType.label": "String", "access.token.claim": "true", "id.token.claim": "false"},
        },
        {
            "name": "sponsor-id-attr", "protocol": "openid-connect",
            "protocolMapper": "oidc-usermodel-attribute-mapper",
            "config": {"user.attribute": "sponsor_id", "claim.name": "sponsor_id", "jsonType.label": "String", "access.token.claim": "true", "id.token.claim": "false"},
        },
    ])
    service_c_scope = ensure_scope(t, "service-c-aud", [{
        "name": "service-c-aud-mapper", "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {"included.client.audience": "service-c", "access.token.claim": "true", "id.token.claim": "false"},
    }])
    groups_scope = ensure_scope(t, "groups-claim", [{
        "name": "groups", "protocol": "openid-connect",
        "protocolMapper": "oidc-group-membership-mapper",
        "config": {"claim.name": "groups", "full.path": "false", "id.token.claim": "true", "access.token.claim": "true", "userinfo.token.claim": "true"},
    }])
    step_up_scope = ensure_scope(t, "step-up-deploy", [{
        "name": "step-up-claim", "protocol": "openid-connect",
        "protocolMapper": "oidc-hardcoded-claim-mapper",
        "config": {"claim.name": "step_up", "claim.value": "deploy_infrastructure", "jsonType.label": "String", "access.token.claim": "true", "id.token.claim": "false"},
    }])

    # 3. Workload client: research-jobs (private_key_jwt)
    rj_jwks = (ROOT / "keys/research-jobs/research-jobs-jwks.json").read_text().strip()
    rj_uid = ensure_client(t, "research-jobs", {
        "clientId": "research-jobs",
        "name": "research-jobs (workload principal)",
        "enabled": True,
        "publicClient": False,
        "clientAuthenticatorType": "client-jwt",
        "serviceAccountsEnabled": True,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "attributes": {"use.jwks.string": "true", "jwks.string": rj_jwks},
    })
    call("PUT", f"/admin/realms/{REALM}/clients/{rj_uid}/default-client-scopes/{agent_id_scope}", t)
    for m_name, cfg in [
        ("anthropic-aud", {"included.custom.audience": "https://api.anthropic.com", "access.token.claim": "true", "id.token.claim": "false"}),
        ("service-b-aud", {"included.client.audience": "service-b", "access.token.claim": "true", "id.token.claim": "false"}),
        ("agentgateway-hop-aud", {"included.client.audience": "agentgateway-hop", "access.token.claim": "true", "id.token.claim": "false"}),
    ]:
        ensure_mapper(t, rj_uid, {
            "name": m_name, "protocol": "openid-connect",
            "protocolMapper": "oidc-audience-mapper", "consentRequired": False, "config": cfg,
        })
    _, sa_user = call("GET", f"/admin/realms/{REALM}/clients/{rj_uid}/service-account-user", t)
    sa_user["attributes"] = {"agent_id": ["research-jobs"], "sponsor_id": ["demo-sponsor"]}
    call("PUT", f"/admin/realms/{REALM}/users/{sa_user['id']}", t, sa_user)

    # 4. Target client: service-c
    ensure_client(t, "service-c", {
        "clientId": "service-c", "name": "service-c (downstream target)",
        "enabled": True, "publicClient": False, "serviceAccountsEnabled": False,
        "standardFlowEnabled": False, "directAccessGrantsEnabled": False,
    })

    # 5. Direct RFC 8693 demo middleman: service-b (private_key_jwt + token-exchange)
    sb_jwks = (ROOT / "keys/service-b/service-b-jwks.json").read_text().strip()
    sb_uid = ensure_client(t, "service-b", {
        "clientId": "service-b", "name": "service-b (RFC 8693 middleman)",
        "enabled": True, "publicClient": False, "clientAuthenticatorType": "client-jwt",
        "serviceAccountsEnabled": True, "standardFlowEnabled": False, "directAccessGrantsEnabled": False,
        "attributes": {
            "use.jwks.string": "true", "jwks.string": sb_jwks,
            "standard.token.exchange.enabled": "true",
        },
    })
    for sid in (agent_id_scope, service_c_scope):
        call("PUT", f"/admin/realms/{REALM}/clients/{sb_uid}/default-client-scopes/{sid}", t)

    # 6. Gateway hop client: agentgateway-hop (client-secret + token-exchange)
    gw_uid = ensure_client(t, "agentgateway-hop", {
        "clientId": "agentgateway-hop", "name": "agentgateway-hop (RFC 8693 gateway)",
        "enabled": True, "publicClient": False, "clientAuthenticatorType": "client-secret",
        "secret": env["AGENTGATEWAY_CLIENT_SECRET"],
        "serviceAccountsEnabled": True, "standardFlowEnabled": False, "directAccessGrantsEnabled": False,
        "attributes": {"standard.token.exchange.enabled": "true"},
    })
    for sid in (agent_id_scope, service_c_scope, groups_scope):
        call("PUT", f"/admin/realms/{REALM}/clients/{gw_uid}/default-client-scopes/{sid}", t)

    # 7. Human developer OBO client: dev-cli + groups + alice-dev / bob-admin
    _, existing_groups = call("GET", f"/admin/realms/{REALM}/groups", t)
    gmap = {g["name"]: g["id"] for g in existing_groups}
    for gname in ("devs", "platform-admins"):
        if gname not in gmap:
            call("POST", f"/admin/realms/{REALM}/groups", t, {"name": gname})
    _, existing_groups = call("GET", f"/admin/realms/{REALM}/groups", t)
    gmap = {g["name"]: g["id"] for g in existing_groups}

    for uname, grp in (("alice-dev", "devs"), ("bob-admin", "platform-admins")):
        _, found = call("GET", f"/admin/realms/{REALM}/users?username={uname}&exact=true", t)
        if not found:
            call("POST", f"/admin/realms/{REALM}/users", t, {
                "username": uname, "enabled": True, "emailVerified": True,
                "email": f"{uname}@example.local", "firstName": uname.split("-")[0].title(), "lastName": "Demo",
                "credentials": [{"type": "password", "value": env["DEMO_USER_PASSWORD"], "temporary": False}],
            })
            _, found = call("GET", f"/admin/realms/{REALM}/users?username={uname}&exact=true", t)
        call("PUT", f"/admin/realms/{REALM}/users/{found[0]['id']}/groups/{gmap[grp]}", t)

    dc_uid = ensure_client(t, "dev-cli", {
        "clientId": "dev-cli", "name": "dev-cli (Human OBO + Step-Up demo)",
        "enabled": True, "publicClient": False, "clientAuthenticatorType": "client-secret",
        "secret": env["DEV_CLI_SECRET"],
        "directAccessGrantsEnabled": True, "standardFlowEnabled": False, "serviceAccountsEnabled": False,
    })
    call("PUT", f"/admin/realms/{REALM}/clients/{dc_uid}/default-client-scopes/{groups_scope}", t)
    call("PUT", f"/admin/realms/{REALM}/clients/{dc_uid}/optional-client-scopes/{step_up_scope}", t)
    ensure_mapper(t, dc_uid, {
        "name": "agentgateway-hop-aud", "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper", "consentRequired": False,
        "config": {"included.client.audience": "agentgateway-hop", "access.token.claim": "true", "id.token.claim": "false"},
    })
    print("Provisioned agents-prod realm cleanly.")


if __name__ == "__main__":
    main()
