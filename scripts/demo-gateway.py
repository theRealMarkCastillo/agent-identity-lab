#!/usr/bin/env python3
"""Demo 2: agentgateway (:9090) — RFC 9728 MCP discovery, HTTP RFC 8693 downscoping, and MCP tool CEL policy."""
import json
import urllib.error
import urllib.request

from jwt_helper import mint_workload_jwt

GW = "http://localhost:9090"


def req(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def main():
    jwt = mint_workload_jwt("research-jobs")

    print("=== 1) Unauthenticated checks & RFC 9728 MCP OAuth Discovery ===")
    st, _, _ = req("GET", f"{GW}/service-c")
    print(f"GET /service-c (no token): HTTP {st}")
    assert st == 401

    st_m, hdrs_m, _ = req("POST", f"{GW}/mcp")
    www_auth = hdrs_m.get("www-authenticate") or hdrs_m.get("WWW-Authenticate") or ""
    print(f"POST /mcp (no token): HTTP {st_m} | WWW-Authenticate: {www_auth}")
    assert st_m == 401 and "resource_metadata=" in www_auth

    st_p, _, txt_p = req("GET", f"{GW}/.well-known/oauth-protected-resource/mcp")
    prm = json.loads(txt_p)
    print(f"RFC 9728 metadata: HTTP {st_p} authz_servers={prm['authorization_servers']} scopes={prm['scopes_supported']}")
    assert st_p == 200 and "agents-prod" in prm["authorization_servers"][0]

    print("\n=== 2) HTTP downscoping via RFC 8693 (/service-c -> echo-c) ===")
    st, _, txt = req("GET", f"{GW}/service-c", headers={"Authorization": f"Bearer {jwt}"})
    d = json.loads(txt)
    print(f"HTTP {st}: azp={d['azp']} aud={d['aud']} agent_id={d['agent_id']} sponsor_id={d['sponsor_id']}")
    assert st == 200 and d["aud"] == "service-c" and d["agent_id"] == "research-jobs"

    print("\n=== 3) MCP per-tool CEL policy (/mcp -> mcp-tools) ===")
    mcp_h = {
        "Authorization": f"Bearer {jwt}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    st, hdrs, _ = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "demo", "version": "1.0"}},
    }, mcp_h)
    sid = hdrs.get("mcp-session-id") or hdrs.get("Mcp-Session-Id")
    if sid:
        mcp_h["Mcp-Session-Id"] = sid

    st_r, _, _ = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "gcp-storage-read", "arguments": {"object_name": "budget.json"}},
    }, mcp_h)
    print(f"tools/call gcp-storage-read: HTTP {st_r} (ALLOW)")
    assert st_r == 200

    st_d, _, txt_d = req("POST", f"{GW}/mcp", {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "deploy_infrastructure", "arguments": {"target": "prod"}},
    }, mcp_h)
    print(f"tools/call deploy_infrastructure: HTTP {st_d} (DENY: {txt_d.strip()})")
    assert st_d in (400, 403)
    print("\nGateway demo verified.")


if __name__ == "__main__":
    main()
