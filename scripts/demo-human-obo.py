#!/usr/bin/env python3
"""Demo 3: Human Developer OBO, Group-Based IT Governance, and Step-Up Elevation (RFC 9470-style)."""
import json
import subprocess
import urllib.error
import urllib.request

from jwt_helper import CA_CERT, TOKEN_URL, load_env

GW = "http://localhost:9090"
ENV = load_env()


def login_user(username: str, scope: str = "") -> str:
    cmd = [
        "curl", "-sS", "--fail-with-body",
        "--cacert", CA_CERT,
        "-X", "POST", TOKEN_URL,
        "-d", "grant_type=password",
        "-d", "client_id=dev-cli",
        "-d", f"client_secret={ENV['DEV_CLI_SECRET']}",
        "-d", f"username={username}",
        "-d", f"password={ENV['DEMO_USER_PASSWORD']}",
    ]
    if scope:
        cmd.extend(["-d", f"scope={scope}"])
    return json.loads(subprocess.check_output(cmd, text=True))["access_token"]


def req(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def mcp_session(tok: str, name: str) -> dict:
    h = {
        "Authorization": f"Bearer {tok}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    _, hdrs, _ = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": name, "version": "1.0"}},
    }, h)
    sid = hdrs.get("mcp-session-id") or hdrs.get("Mcp-Session-Id")
    if sid:
        h["Mcp-Session-Id"] = sid
    return h


def test_user(username: str, expect_deploy_allow: bool):
    tok = login_user(username)
    print(f"\n=== Developer: {username} ===")
    st, _, txt = req("GET", f"{GW}/service-c", headers={"Authorization": f"Bearer {tok}"})
    d = json.loads(txt)
    print(f"  Human OBO /service-c -> HTTP {st}: user={d['preferred_username']} groups={d['groups']} aud={d['aud']} azp={d['azp']}")
    assert st == 200 and d["preferred_username"] == username and d["aud"] == "service-c"

    h = mcp_session(tok, username)
    st_r, _, _ = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "gcp-storage-read", "arguments": {"object_name": "budget.json"}},
    }, h)
    print(f"  MCP gcp-storage-read      -> HTTP {st_r} ({'ALLOW' if st_r == 200 else 'DENY'})")
    assert st_r == 200

    st_d, _, txt_d = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "deploy_infrastructure", "arguments": {"target": "prod"}},
    }, h)
    print(f"  MCP deploy_infrastructure -> HTTP {st_d} ({'ALLOW' if st_d == 200 else 'DENY'})")
    assert (st_d == 200) if expect_deploy_allow else (st_d in (400, 403)), txt_d


def test_step_up(username: str):
    print(f"\n=== Step-Up Elevation: {username} (scope=openid step-up-deploy) ===")
    tok = login_user(username, scope="openid step-up-deploy")
    h = mcp_session(tok, username)
    st_d, _, txt_d = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "deploy_infrastructure", "arguments": {"target": "prod-step-up"}},
    }, h)
    print(f"  MCP deploy_infrastructure (after step-up) -> HTTP {st_d} ({'ALLOW' if st_d == 200 else 'DENY'})")
    assert st_d == 200, txt_d


def main():
    test_user("alice-dev", expect_deploy_allow=False)
    test_step_up("alice-dev")
    test_user("bob-admin", expect_deploy_allow=True)
    print("\nHuman OBO, Step-Up Elevation & group-based IT governance verified.")


if __name__ == "__main__":
    main()
