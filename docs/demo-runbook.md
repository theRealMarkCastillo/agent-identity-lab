# Agent Identity Lab — Demo Runbook

A 5-minute walkthrough running all demos locally on `https://localhost:8443` (Keycloak) and `http://localhost:9090` (`agentgateway`).

```mermaid
flowchart LR
    Runner["Local Machine"]
    Runner -->|Demo 1: RFC 8693<br/>demo-downscope.py| KC["Keycloak :8443<br/>(agents-prod)"]
    Runner -->|Demo 2: Workload<br/>demo-gateway.py| GW["agentgateway :9090<br/>RFC 9728 + CEL + RFC 8693"]
    Runner -->|Demo 3: Human OBO + Step-Up<br/>demo-human-obo.py| GW
    Runner -->|"Demo 4 (optional): RFC 7523<br/>demo-anthropic-wif.py"| ANT[Anthropic API]
    Runner -->|"Demo 5 (optional): SaaS MCP<br/>demo-github-mcp.py"| GW
    GW -->|/service-c| EC[echo-c<br/>aud=service-c]
    GW -->|/mcp| MCP[mcp-tools<br/>read ALLOW / deploy DENY]
    GW -->|"/github-mcp (PAT injected)"| GH[GitHub Hosted MCP<br/>3 read tools, 1 repo]
```

## Preflight

```bash
./scripts/bootstrap.sh
curl -s --cacert certs/ca.crt -o /dev/null -w "keycloak_http=%{http_code}\n" \
  https://localhost:8443/realms/agents-prod/.well-known/openid-configuration
```

Expected: `keycloak_http=200`.

## Demo 1 — Direct Internal Downscoping (`RFC 8693`)

```bash
python3 scripts/demo-downscope.py
```

Shows `research-jobs` minting a broad token (`aud` includes `https://api.anthropic.com`, `service-b`, `agentgateway-hop`), `service-b` exchanging it for **`aud: "service-c"` only** while preserving `agent_id: research-jobs`, and verifiers returning `200 ALLOW` for `service-c` and `403 DENY` for `https://api.anthropic.com`.

## Demo 2 — `agentgateway` (`RFC 9728` Discovery + HTTP Downscoping + MCP Tool CEL)

```bash
python3 scripts/demo-gateway.py
```

Verifies:
1. Unauthenticated `POST /mcp` returns `401` with `WWW-Authenticate: Bearer resource_metadata="http://localhost:9090/.well-known/oauth-protected-resource/mcp"`, and `GET /.well-known/oauth-protected-resource/mcp` advertises Keycloak `agents-prod`.
2. `GET /service-c` returns `200` with gateway-downscoped `aud: "service-c"`, `azp: "agentgateway-hop"`, `agent_id: "research-jobs"`.
3. `POST /mcp` allows `gcp-storage-read` (`200`) and denies `deploy_infrastructure` (`400`).

## Demo 3 — Human Developer OBO, Group Governance & Step-Up Elevation

```bash
python3 scripts/demo-human-obo.py
```

Verifies:
- `alice-dev` (`groups: ["devs"]`): `/service-c` Human OBO `200`, MCP `gcp-storage-read` `200 ALLOW`, MCP `deploy_infrastructure` `400 DENY`.
- `alice-dev` after Step-Up (`scope=openid step-up-deploy`): MCP `deploy_infrastructure` **`200 ALLOW`**.
- `bob-admin` (`groups: ["platform-admins"]`): MCP `deploy_infrastructure` **`200 ALLOW`** directly.

## Demo 4 (Optional) — External Federation to Anthropic (`RFC 7523`, Inline JWKS)

```bash
python3 scripts/demo-anthropic-wif.py --print-inline-jwks
```

Paste the printed JSON array into Anthropic Console → Settings → Workload identity → Add OIDC issuer (`https://localhost:8443/realms/agents-prod`), create a federation rule matching `agent_id = research-jobs`, set the 4 `ANTHROPIC_*` IDs in `.env`, and run:

```bash
python3 scripts/demo-anthropic-wif.py
```

## Demo 5 (Optional) — 3rd-Party SaaS MCP (GitHub Hosted MCP)

Create a read-only fine-grained GitHub PAT scoped to **one** repo (`Contents: Read-only`, `Issues: Read-only`), add `GITHUB_MCP_TOKEN`, `GITHUB_MCP_OWNER`, `GITHUB_MCP_REPO` (and optionally `GITHUB_MCP_DENIED_REPO`) to `.env`, restart the gateway, and run:

```bash
docker compose up -d agentgateway
python3 scripts/demo-github-mcp.py
```

Proves credential isolation (the caller sends only a Keycloak JWT), CEL tool filtering (40+ GitHub tools filtered down to `get_file_contents`, `get_me`, `list_issues`), gateway-blocked `create_issue` (`400 DENY`), and upstream repo isolation.

## Demo 6 — Instant Revocation

1. Open Keycloak Admin UI at `https://localhost:8443/admin/` (`admin` + `KC_ADMIN_PASSWORD` from `.env`).
2. Select realm `agents-prod` → **Clients** → `research-jobs` → toggle **Enabled** to **Off**.
3. Re-run `python3 scripts/demo-downscope.py` → fails immediately with `invalid_client`.
4. Toggle **Enabled** back to **On** to restore.
