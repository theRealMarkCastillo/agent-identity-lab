#!/usr/bin/env python3
"""Demo 5 (optional, BYO fine-grained GitHub PAT): 3rd-Party SaaS MCP via agentgateway (/github-mcp)."""
import json
import sys
import urllib.error
import urllib.request

from jwt_helper import load_env, mint_workload_jwt

GW = "http://localhost:9090/github-mcp"


def post(body, headers):
    req = urllib.request.Request(GW, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def parse_sse_json(txt: str) -> dict:
    line = next((l[5:].strip() for l in txt.splitlines() if l.startswith("data:")), txt)
    return json.loads(line)


def main():
    env = load_env()
    if not env.get("GITHUB_MCP_TOKEN"):
        print("GITHUB_MCP_TOKEN is not set in .env.")
        print("1. Create a read-only fine-grained GitHub PAT scoped to ONE repo (Contents + Issues: Read-only).")
        print("2. Add GITHUB_MCP_TOKEN, GITHUB_MCP_OWNER, and GITHUB_MCP_REPO to .env.")
        print("3. Run: docker compose up -d agentgateway && python3 scripts/demo-github-mcp.py")
        sys.exit(1)

    owner = env.get("GITHUB_MCP_OWNER") or "theRealMarkCastillo"
    repo = env.get("GITHUB_MCP_REPO") or "agent-identity-lab"
    denied_repo = env.get("GITHUB_MCP_DENIED_REPO")

    jwt = mint_workload_jwt("research-jobs")
    h = {
        "Authorization": f"Bearer {jwt}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    st, hdrs, _ = post({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "demo", "version": "1.0"}},
    }, h)
    assert st == 200
    sid = hdrs.get("mcp-session-id") or hdrs.get("Mcp-Session-Id")
    if sid:
        h["Mcp-Session-Id"] = sid

    st, _, txt = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, h)
    tools = [t["name"] for t in parse_sse_json(txt)["result"]["tools"]]
    print(f"1) tools/list (CEL-filtered from 40+ GitHub tools): {tools}")
    assert set(tools) == {"get_file_contents", "get_me", "list_issues"}

    st, _, txt = post({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "get_file_contents", "arguments": {"owner": owner, "repo": repo, "path": "README.md"}},
    }, h)
    res = parse_sse_json(txt)["result"]
    print(f"2) get_file_contents({owner}/{repo}/README.md): HTTP {st} ALLOW ({res['content'][0]['text']})")
    assert st == 200 and not res.get("isError")

    st, _, txt = post({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "create_issue", "arguments": {"owner": owner, "repo": repo, "title": "blocked"}},
    }, h)
    print(f"3) create_issue({owner}/{repo}): HTTP {st} GW CEL DENY ({txt.strip()})")
    assert st in (400, 403)

    if denied_repo:
        st, _, txt = post({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "get_file_contents", "arguments": {"owner": owner, "repo": denied_repo, "path": "README.md"}},
        }, h)
        res = parse_sse_json(txt)["result"]
        print(f"4) get_file_contents({owner}/{denied_repo}): HTTP {st} UPSTREAM REPO ISOLATION ({res['content'][0]['text'][:100]}...)")
        assert res.get("isError") or "404" in res["content"][0]["text"]

    print("\nGitHub 3rd-party SaaS MCP two-layer downscoping verified.")


if __name__ == "__main__":
    main()
