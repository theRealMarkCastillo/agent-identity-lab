# Agent Identity Lab

A self-contained local Docker Compose lab demonstrating modern **AI Agent & Enterprise Identity patterns** with **Keycloak 26** and **agentgateway v1.7.0** — zero static API keys, zero cloud dependencies required to run the core demos.

```mermaid
flowchart LR
    subgraph Local["Local Stack (Docker Compose)"]
        Client["Workload (research-jobs)<br/>or Developer (alice-dev / bob-admin)"]
        KC["Keycloak 26.8.2 (:8443)<br/>realm: agents-prod"]
        PG[(Postgres 16)]
        GW["agentgateway v1.7.0 (:9090)<br/>RFC 9728 + JWT + CEL + RFC 8693"]
        EC["echo-c (service-c)<br/>JWT claim inspector"]
        MCP["mcp-tools (FastMCP)<br/>gcp-storage-read / deploy_infrastructure"]

        KC --> PG
        Client -->|1. Mint JWT| KC
        Client -->|2. Call HTTP / MCP / LLM| GW
        GW -->|RFC 8693 token exchange| KC
        GW -->|/service-c| EC
        GW -->|/mcp| MCP
    end

    Client -.->|Optional Demo 4: RFC 7523<br/>Inline JWKS, no tunnel| ANT[Anthropic API]
```

## What It Demonstrates

1. **Secretless Workload Identity (`private_key_jwt`):** agents authenticate to Keycloak with locally signed RS256 assertions — no passwords or shared client secrets.
2. **Internal Downscoping (`RFC 8693`):** narrow a broad token (`[anthropic, service-b, agentgateway-hop]`) to a single downstream audience (`aud: service-c`) while preserving `agent_id` and `sponsor_id`.
3. **LLM / MCP Gateway Governance (`agentgateway`):** offline RS256 JWT verification, native CEL per-tool authorization (`gcp-storage-read` allowed, `deploy_infrastructure` denied), transparent `RFC 8693` downscoping, and **`RFC 9728` MCP OAuth Protected Resource Metadata** discovery.
4. **Human Developer OBO & Step-Up Elevation (`RFC 9470`-style):** group-based governance (`alice-dev` in `devs` vs. `bob-admin` in `platform-admins`) plus on-demand `step-up-deploy` elevation.
5. **External Workload Identity Federation (`RFC 7523`, optional BYO Anthropic Console):** swap a local Keycloak JWT for a short-lived Anthropic Bearer token using Inline JWKS — no public tunnel required.

## Quickstart (60 seconds)

Prerequisites: Docker Desktop / Colima (`docker compose`), `python3`, `openssl`, `curl`.

```bash
git clone https://github.com/theRealMarkCastillo/agent-identity-lab.git
cd agent-identity-lab
chmod +x scripts/bootstrap.sh
./scripts/bootstrap.sh
```

Run the demos:

```bash
# Demo 1: Direct internal RFC 8693 downscoping (research-jobs -> service-b -> service-c)
python3 scripts/demo-downscope.py

# Demo 2: agentgateway (RFC 9728 discovery + /service-c downscoping + /mcp CEL allow/deny)
python3 scripts/demo-gateway.py

# Demo 3: Human Developer OBO (alice-dev vs bob-admin) + Step-Up Elevation
python3 scripts/demo-human-obo.py

# Demo 4 (optional, requires your own Anthropic Console OIDC issuer):
python3 scripts/demo-anthropic-wif.py --print-inline-jwks

# Demo 5 (optional, requires a read-only fine-grained GitHub PAT in .env):
python3 scripts/demo-github-mcp.py
```

## Documentation

- **[Identity Patterns & IDP Guide](docs/identity-patterns-guide.md)** — deep reference with 12 Mermaid diagrams (Workload Identity vs. Human OAuth, External Federation `RFC 7523`, Internal Downscoping `RFC 8693`, `agentgateway`, Human OBO, Token Vaults, GitHub Enterprise SSO, Step-Up `RFC 9470`, and `RFC 9728` MCP discovery).
- **[Demo Runbook](docs/demo-runbook.md)** — step-by-step live demo walkthrough including instant revocation.

## Troubleshooting

- **`CERTIFICATE_VERIFY_FAILED ... Missing Authority Key Identifier`** (Homebrew Python 3.13+): your `certs/` folder was made by an older version of `bootstrap.sh`. Pull the latest and rerun `./scripts/bootstrap.sh`; it detects and regenerates old certs automatically.
- **Keycloak never becomes ready / `password authentication failed for user "keycloak"`**: a database from an earlier run doesn't match your current `.env`. Bootstrap resets it automatically when it generates a new `.env`. To force a clean start: `docker compose down -v && rm -rf .env certs keys && ./scripts/bootstrap.sh`.
- **Port already in use**: something else is listening on `8443` or `9090`. Stop it, or change the host ports in `docker-compose.yml`.

## Cleanup

```bash
docker compose down -v
```

## License

MIT — see [LICENSE](LICENSE).
