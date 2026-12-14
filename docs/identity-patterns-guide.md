---
title: Agent Identity Patterns — Keycloak IDP, External Federation, Downscoping, and OBO
created: 2026-12-14
updated: 2026-12-14
status: verified locally via Docker Compose
---

# Agent Identity Patterns — Keycloak IDP, External Federation, Downscoping, and OBO

A practical reference covering a local Docker Compose stack (`localhost:8443` and `localhost:9090`), how it replaces static API keys, and how the three identity patterns fit together.

---

## 1. The Local Infrastructure Setup (Docker Compose)

- **Local Compose stack:** runs **Keycloak 26.8.2 + Postgres 16** (`127.0.0.1:8443`), **`agentgateway` v1.7.0** (`127.0.0.1:9090`), **`mcp-tools`**, and **`echo-c`** (no separate `opa` or `pep-adapter` required).
- **Network binding:** published ports bind to `127.0.0.1` (`:8443` and `:9090`) only; Keycloak's internal HTTP `:8080` is reachable only on the private Docker network for `agentgateway`.
- **Realm:** `agents-prod` (access tokens live 300s, signed RS256).
- **Admin UI:** `https://localhost:8443/admin/` (user `admin`, password `KC_ADMIN_PASSWORD` generated in `.env` by `./scripts/bootstrap.sh`).

```mermaid
flowchart LR
    subgraph Local["Local Machine (localhost)"]
        subgraph Client["Workload / CLI Client"]
            Key[(research-jobs.key<br/>RSA 2048, never leaves)]
            Helper[demo scripts]
        end
        subgraph Stack["Docker Compose Stack"]
            GW[agentgateway :9090<br/>RFC 9728 + CEL + RFC 8693]
            KC[Keycloak 26.8.2<br/>realm agents-prod]
            PG[(Postgres 16)]
            KC --> PG
        end
        SVC[Internal Service / Resource Server<br/>verifies JWT offline via JWKS]
    end

    subgraph Cloud["External Providers (no inbound tunnel)"]
        ANT[Anthropic /v1/oauth/token<br/>+ Inline RS256 JWKS]
        GCP[GCP Workload Identity Pool<br/>+ uploaded JWKS]
    end

    Key --> Helper
    Helper -->|1. client-assertion JWT| KC
    KC -->|2. 5-min OIDC JWT| Helper
    Helper -->|3. RFC 7523 jwt-bearer| ANT
    Helper -->|3. or GCP STS| GCP
    Helper -->|or Bearer JWT via gateway| GW --> SVC
```

---

## 2. Workload Identity vs. Human User OAuth

In `agents-prod`, agents are **machine-to-machine workload principals**, not human login clients:

- **Human user OAuth (`standardFlowEnabled: true`):** a human opens a browser, logs in, and the app acts as an OIDC client for that user.
- **Agent workload identity (`client-jwt`, `serviceAccountsEnabled: true`, `standardFlowEnabled: false`):**
  - No browser, no password, no shared client secret.
  - Each workload generates an RSA keypair on its own host; the **private key never leaves the host**.
  - Only the **public JWK** is registered in Keycloak.
  - To get a token, the workload signs a 60-second client-assertion JWT locally and exchanges it at Keycloak's `/protocol/openid-connect/token` endpoint for a 5-minute RS256 JWT.

### How a service you own consumes it (Resource Server)

A service you build (e.g. an internal API or MCP server) is **not** an OAuth login client — it is a **Resource Server (token verifier)**:
1. Bundle or fetch Keycloak's public JWKS (`.../protocol/openid-connect/certs` or `jwks.json`).
2. Verify incoming `Authorization: Bearer <jwt>` signatures, `iss`, `aud` (your service's ID), and `exp` locally in-process — zero static shared keys and zero per-request round-trip to Keycloak.

```python
import json, jwt  # PyJWT + cryptography
from jwt.algorithms import RSAAlgorithm

JWKS = json.loads(open("jwks.json").read())["keys"]
KEYS = {k["kid"]: RSAAlgorithm.from_jwk(json.dumps(k)) for k in JWKS}

def verify_agent_jwt(token: str, expected_aud: str) -> dict:
    kid = jwt.get_unverified_header(token)["kid"]
    claims = jwt.decode(
        token,
        key=KEYS[kid],
        algorithms=["RS256"],
        issuer="https://localhost:8443/realms/agents-prod",
        audience=expected_aud,
    )
    # Optional intersection policy (human + agent):
    # assert claims.get("agent_id") == "research-jobs"
    # assert claims.get("sub") in ALLOWED_USERS
    return claims
```

---

## 3. External Federation (`RFC 7523` `jwt-bearer`) — Crossing Trust Boundaries

**Use when:** a workload needs to call an **external provider** (Anthropic, Google Cloud) without storing static `sk-ant-...` keys or GCP service-account JSON files.

### Why no Cloudflare tunnel is needed

Both Anthropic WIF (**Inline keys**) and GCP WIF accept an uploaded public JWKS. They verify your Keycloak JWT signature **offline** against that pasted public key and never connect back to `localhost`. *(Trade-off: if Keycloak rotates its realm signing key, you re-paste the new public key.)*

### Verified `research-jobs` flow (local machine → Keycloak → Anthropic)

```mermaid
sequenceDiagram
    autonumber
    participant W as demo-anthropic-wif.py
    participant K as Keycloak (localhost:8443)
    participant A as Anthropic API (api.anthropic.com)

    Note over W: Sign 60s assertion locally with research-jobs.key
    W->>K: POST /protocol/openid-connect/token (client_assertion)
    K-->>W: 5-min RS256 JWT (agent_id=research-jobs, aud=api.anthropic.com, jti)
    W->>A: POST /v1/oauth/token (jwt-bearer + fdrl_... + wrkspc_...)
    Note over A: Verify RS256 signature offline against pasted Inline JWKS<br/>Check iss, aud, agent_id, unused jti (no inbound callback)
    A-->>W: ~10-min sk-ant-oat01... Bearer token
    W->>A: POST /v1/messages (Authorization: Bearer sk-ant-oat01...)
    A-->>W: 200 OK (WIF_OK)
```

1. **Sign locally:** `scripts/demo-anthropic-wif.py` signs a 60s assertion with `keys/research-jobs/research-jobs.key`.
2. **Mint OIDC JWT:** `POST https://localhost:8443/realms/agents-prod/protocol/openid-connect/token` returns a 5-minute Keycloak JWT (`agent_id: research-jobs`, `aud` includes `https://api.anthropic.com`, unique `jti`).
3. **Federated exchange:** `POST https://api.anthropic.com/v1/oauth/token` with `grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`, `assertion`, `federation_rule_id`, `organization_id`, `service_account_id`, and `workspace_id` returns a ~10-minute `sk-ant-oat01...` Bearer token.
4. **Call Claude:** send `Authorization: Bearer <sk-ant-oat01...>` to `/v1/messages`.

### Key lessons verified live

- **Inline JWKS format:** Anthropic's `Inline keys` field expects the raw JSON **array** (`[...]`) of `use: "sig"` JWK(s) only — strip the outer `{"keys": [...]}` wrapper and any `use: "enc"` key.
- **Matching Keycloak clients:** Keycloak sets `sub` to an opaque UUID for `client-jwt` service accounts, so match rules using `Subject pattern: *` + `Additional claim conditions: agent_id = <client_id>`.
- **All-workspaces rules:** require `workspace_id` (`wrkspc_...`) in the `/v1/oauth/token` body; omitting it returns `401 Authentication failed` (`workspace_id_required` in the Console log).
- **Admin API boundary:** federated `org:admin` tokens act as a service account and manage WIF resources (issuers, rules, service accounts); Anthropic's `/v1/organizations/cost_report`, `/usage_report`, and `/me` return `403 permission_error` (and there is no prepaid credit balance endpoint).

---

## 4. Internal Token Exchange (`RFC 8693` `token-exchange`) — Downscoping

**Use when:** a request hops through **multiple internal services you own** (`Agent A → Service B → Service C`) and you want **least-privilege (downscoping)** at each hop.

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent (research-jobs) / Human
    participant B as Service B (middleman)
    participant K as Keycloak (agents-prod)
    participant C as Service C (ledger-api)
    participant X as Anthropic / Other Service

    A->>B: Call with broad JWT (aud: [anthropic, gcp, service-b])
    B->>K: POST /token (grant_type=token-exchange, subject_token, audience=service-c)
    Note over K: Strip other audiences, keep agent_id / sub via agent-identity scope
    K-->>B: Narrowed JWT (azp=service-b, aud=service-c, agent_id=research-jobs)
    B->>C: Call with narrowed JWT
    C-->>B: 200 ALLOW (enforces agent + human policy)
    B--xX: Replay narrowed JWT?
    X-->>B: 403 DENY (wrong aud)
```

- **Problem:** `research-jobs`'s initial token carries broad audiences (`https://api.anthropic.com`, GCP WIF, `service-b`). Handing that raw token to `service-c` lets `service-c` (or anyone reading its logs) replay it against Anthropic or GCP.
- **Solution (`RFC 8693`):** `service-b` calls Keycloak's `/token` endpoint with:
  - `grant_type=urn:ietf:params:oauth:grant-type:token-exchange`
  - `subject_token=<incoming research-jobs JWT>`
  - `audience=service-c`
- **Result (verified live on Keycloak):** Keycloak returns a new JWT with `azp: service-b`, **`aud: service-c` only** (Anthropic, GCP, and `service-b` stripped), while **preserving `agent_id: research-jobs` and `sponsor_id: demo-sponsor`** via the shared `agent-identity` client scope.
  - `service-c` verifier → **`200 ALLOW`**
  - `https://api.anthropic.com` verifier → **`403 DENY`**

### Keycloak 26 setup notes

- Enable `standard.token.exchange.enabled: true` on the middleman client (`service-b`).
- The incoming `subject_token` must include `service-b` in its `aud` (otherwise Keycloak returns `Client is not within the token audience`).
- The target audience (`service-c`) must be in a **default** client scope (with an `oidc-audience-mapper`) on `service-b` (otherwise Keycloak returns `Requested audience not available: service-c`).
- Custom identity claims (`agent_id`, `sponsor_id`) must live as attributes on the agent's service-account user mapped through a shared client scope (`agent-identity`) so they survive the exchange.

---

## 5. OBO (On-Behalf-Of) and Dual-Principal Policies

Both **human OBO** and **agent delegation** use the same `RFC 8693` internal token-exchange mechanics — the difference is whose identity is in `subject_token`:

| Pattern | `sub` (Initiator) | `act` / `azp` / `agent_id` (Actor) | What `service-c` enforces |
|---|---|---|---|
| **Pure Workload** | Agent (`research-jobs`) | Agent (`research-jobs` or `service-b`) | Agent-only policy (`agent_id == research-jobs`) |
| **Human OBO** | Human (`alice-dev`) | Agent / Service (`service-b`) | Human's permissions (`sub == alice-dev`), preventing confused-deputy escalation |
| **Dual / Intersection** | Human (`alice-dev`) | Agent (`research-jobs`) | **Both must be allowed** (e.g. `alice-dev` is admin, but `research-jobs` is read-only → writes denied) |

---

## 6. Complete Combination Matrix & Decision Flow

```mermaid
flowchart TD
    Start([Agent needs to call a target]) --> Who{Target owned by<br/>you or external?}
    Who -->|External SaaS / Cloud| ExtWho{Act as the human<br/>user or as a workload?}
    ExtWho -->|As the human user<br/>e.g. Alice's Drive/GitHub| UserOAuth["User OAuth (Auth Code + PKCE)<br/>External sees human only"]
    ExtWho -->|As a workload / service acct<br/>e.g. Anthropic, GCP| WIF["External Federation (RFC 7523 jwt-bearer)<br/>External sees workload/service acct"]

    Who -->|Your own internal service| Hops{Multi-hop or<br/>human user involved?}
    Hops -->|1 hop, workload only| DirectJWT["Direct JWT Verification (Resource Server)<br/>Verify Keycloak JWT offline via JWKS"]
    Hops -->|2+ hops, workload only| Downscope["Internal Downscoping (RFC 8693)<br/>Narrow aud to target, keep agent_id"]
    Hops -->|Human in the loop| OBO["Human OBO / Dual-Principal (RFC 8693)<br/>Carries sub (human) + agent_id/act;<br/>enforces human or intersection policy"]
```

| Who initiates? | Target | Act as whom? | Mechanism / Standard | What target sees |
|---|---|---|---|---|
| **Human → Agent** | External SaaS (GitHub, Drive, Slack) | **Human** | User OAuth (Auth Code + PKCE) | Human (`alice-dev`) |
| **Machine / Agent** *(no user)* | External Cloud / API (Anthropic, GCP) | **Workload** | External Federation (`RFC 7523` `jwt-bearer`) | Service account (`research-jobs`) |
| **Human → Agent** | External Cloud / API *(shared org acct)* | **Workload** *(app-level)* | External Federation (`RFC 7523` `jwt-bearer`) | Service account only *(your app audits which human asked)* |
| **Agent** *(1 hop)* | Your internal service | **Workload** | Direct JWT verification (Resource Server) | `agent_id` + `sponsor_id` |
| **Agent → Svc B → Svc C** *(2+ hops)* | Your downstream service | **Workload** *(narrowed)* | Internal Downscoping (`RFC 8693` `token-exchange`) | `aud: service-c` only + `agent_id` |
| **Human → Agent → Svc C** | Your internal service | **Human + Agent** | Human OBO / Dual-Principal (`RFC 8693`) | `sub` (human) + `act`/`agent_id` (intersection policy) |

---

## 7. Operations: Revocation, Key Rotation, and TLS

### Revocation & residual window

Disabling a client in Keycloak (`Enabled = Off`) blocks **new** token minting immediately (`invalid_client`). However, because tokens are verified offline via signatures, **already-minted tokens stay valid until they expire**:
- **Keycloak JWT:** up to **5 minutes** (`300s` realm lifespan)
- **Anthropic federated token:** up to **~10 minutes** (`600s` rule lifetime)
- **GCP federated token:** up to **~5 minutes** (capped at remaining Keycloak JWT life)

If an internal Resource Server needs instant mid-token revocation, check a short local/Redis denylist by `agent_id` or `jti` after signature verification.

### Key rotation (two separate keys)

| Key | Who holds private key? | What to update on rotation |
|---|---|---|
| **Workload key** (e.g. `research-jobs.key`) | Workload host (local machine) | Register new public JWK on that client in Keycloak (`provision_keycloak.py`). **No changes needed in Anthropic, GCP, or Resource Servers.** |
| **Keycloak realm signing key** (`agents-prod`) | Keycloak (`localhost`) | Export new `use: "sig"` JWK and **re-paste** into Anthropic (`Inline keys`), re-upload to GCP WIF, and refresh `jwks.json` on internal Resource Servers. |

### TLS certificate & hostname

- Keycloak serves `:8443` with a self-signed local dev CA (`certs/ca.crt`), generated locally by `./scripts/bootstrap.sh`.
- Pass `--cacert certs/ca.crt` to `curl` (or trust `certs/ca.crt` locally if connecting from a browser or IDE).

---

## 8. Adding an LLM/MCP Gateway Hop (`agentgateway`)

Instead of having every agent implement `RFC 8693` token exchange—or having every backend implement JWT verification, policy checks, and audit logging—you can put **`agentgateway`** (`localhost:9090`, `cr.agentgateway.dev/agentgateway:v1.7.0`) in front of your MCP/HTTP/LLM backends:

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent (research-jobs)
    participant G as agentgateway (:9090)
    participant K as Keycloak (:8080 internal)
    participant C as Backend (service-c / echo-c)

    A->>G: GET /service-c (Bearer: broad JWT, aud includes agentgateway-hop)
    Note over G: 1. jwtAuth verifies RS256 offline via jwks.json<br/>2. CEL authorization: jwt.agent_id == 'research-jobs'
    G->>K: POST /token (RFC 8693 token-exchange, client=agentgateway-hop, aud=service-c)
    K-->>G: Narrowed JWT (azp=agentgateway-hop, aud=service-c, agent_id=research-jobs)
    G->>C: Forward request with narrowed JWT
    C-->>A: 200 OK (sees only aud=service-c + agent_id + sponsor_id)
```

### What `agentgateway` changes in the mix

1. **Zero-code downscoping (`/service-c`):** `backendAuth.oauthTokenExchange` performs `RFC 8693` transparently at the gateway hop, so neither the agent nor `service-c` needs token-exchange logic.
2. **Per-tool MCP authorization without `opa`/`pep-adapter` (`/mcp`):** `mcpAuthorization` enforces CEL rules on `mcp.tool.name` (e.g. allowing `gcp-storage-read` while denying `deploy_infrastructure`).
3. **Centralized LLM routing & audit (`/anthropic`):** every LLM/MCP call logs `agent_id`, `sponsor_id`, and `mcp.tool.name` at one choke point, and external LLM credentials (or WIF tokens) are mediated at the edge.

---

## 9. Enterprise IT Governance & External SaaS Token Vaults

When an enterprise governs developers' AI clients across **both** internal MCP servers and external SaaS MCP servers (GitHub, Atlassian, Slack), the gateway stays the same single Policy Enforcement Point — only the **outbound credential handoff** changes:

```mermaid
flowchart LR
    Dev[Developer AI Client<br/>Corporate Keycloak JWT<br/>sub + groups] --> GW[agentgateway :9090<br/>1. Verify corporate JWT<br/>2. Enforce CEL tool policy<br/>3. Central audit log]
    GW -->|Internal MCP / API<br/>RFC 8693 downscoped JWT| IntMCP[Owned Internal MCP<br/>verifies sub + groups + aud]
    GW -->|External SaaS MCP<br/>if CEL allows| Vault[(Token Vault<br/>stores user OAuth tokens<br/>& refresh tokens)]
    Vault -->|Injects user's SaaS OAuth token| SaaS[External SaaS MCP<br/>GitHub / Atlassian / Slack]
```

### Why external SaaS MCPs need a Token Vault

- External SaaS providers (GitHub, Atlassian, Slack) normally authenticate via **user-level OAuth**, not your internal Keycloak JWT, and their OAuth scopes are coarse (e.g., full `repo`).
- Instead of handing raw GitHub/Atlassian OAuth tokens to every AI client on developer laptops, enterprise deployments store and refresh each user's external OAuth tokens inside a **Token Vault** (Auth0 Token Vault, HashiCorp Vault, Okta/Keycloak Identity Brokering, or gateway-managed OAuth storage) behind `agentgateway`.
- **Result:** the developer's AI client only ever holds a short-lived corporate Keycloak JWT. `agentgateway` enforces IT's per-tool rules (`devs` can read; only `platform-admins` can deploy/delete) **before** the Token Vault ever injects the user's SaaS token and forwards the call.

### Live Human OBO governance demo (`alice-dev` vs `bob-admin`)

```mermaid
sequenceDiagram
    autonumber
    participant Alice as alice-dev (groups: devs)
    participant Bob as bob-admin (groups: platform-admins)
    participant GW as agentgateway (:9090)
    participant MCP as mcp-tools (demo-tools)

    Alice->>GW: tools/call gcp-storage-read (Keycloak JWT)
    GW->>MCP: CEL allows read
    MCP-->>Alice: 200 ALLOW

    Alice->>GW: tools/call deploy_infrastructure (Keycloak JWT)
    GW--xAlice: 400 DENY (devs cannot deploy)

    Bob->>GW: tools/call deploy_infrastructure (Keycloak JWT)
    GW->>MCP: CEL allows platform-admins
    MCP-->>Bob: 200 ALLOW (DEPLOY EXECUTED)
```

Provisioned in `agents-prod` and enforced on `agentgateway:9090`:
- **`alice-dev`** (`groups: ["devs"]`): `/service-c` Human OBO `200` (`aud: service-c`), MCP `gcp-storage-read` **`200 ALLOW`**, MCP `deploy_infrastructure` **`400 DENY`**.
- **`bob-admin`** (`groups: ["platform-admins"]`): `/service-c` Human OBO `200` (`aud: service-c`), MCP `gcp-storage-read` **`200 ALLOW`**, MCP `deploy_infrastructure` **`200 ALLOW`**.

### 9.1 Private Company SaaS with Corporate SSO (e.g. GitHub Enterprise Org)

When a company hosts private repos in GitHub Enterprise Cloud connected to its corporate IDP (Keycloak / Okta / Entra) via **SAML SSO + SCIM**:

- **What SSO solves:** user lifecycle and org gating. Disabling a developer in the corporate IDP cuts off access to the private GitHub org, and GitHub requires tokens to be **SSO-authorized** for that org.
- **What SSO does *not* replace:** GitHub's API and MCP server still do **not** accept your Keycloak/Okta JWT as an `Authorization: Bearer` header. Outbound calls still require a **GitHub-issued token**.

| Pattern | Outbound GitHub Token | Needs per-user Token Vault? | What GitHub sees |
|---|---|---|---|
| **A. Developer-scoped (Human OBO)** | User's SSO-authorized GitHub App / OAuth token (`ghu_...`) | **Yes** (stores & refreshes per-user tokens) | The **developer** (`alice-dev`) — GitHub enforces Alice's exact repo permissions and logs her name |
| **B. Org/Machine-scoped (GitHub App)** | Short-lived (1h) GitHub App installation token (`ghs_...`) signed with App private key | **No** (single App private key on gateway/minter) | The **GitHub App bot** — repo/permission-scoped by IT; `agentgateway` audit log ties calls back to `alice-dev` |

#### Pattern A — Developer-scoped (SSO + Token Vault)

```mermaid
sequenceDiagram
    autonumber
    participant Dev as alice-dev AI Client
    participant GW as agentgateway (:9090)
    participant V as Token Vault
    participant GH as Private GitHub Org MCP (SAML SSO)

    Dev->>GW: tools/call github.create_pr (Corporate Keycloak JWT)
    Note over GW: Verify corporate JWT + enforce CEL tool policy<br/>(blocks delete_repo even if GitHub scope allows it)
    GW->>V: Fetch SSO-authorized ghu_... token for alice-dev
    V-->>GW: alice-dev GitHub user token (ghu_...)
    GW->>GH: Forward MCP call with Bearer ghu_...
    GH-->>Dev: 200 OK (attributed to alice-dev in GitHub audit log)
```

#### Pattern B — Org/Machine-scoped (GitHub App Installation Token)

```mermaid
sequenceDiagram
    autonumber
    participant Dev as alice-dev AI Client
    participant GW as agentgateway (:9090)
    participant App as GitHub App Minter (App private key)
    participant GH as Private GitHub Org MCP

    Dev->>GW: tools/call github.get_issue (Corporate Keycloak JWT)
    Note over GW: Verify corporate JWT + enforce CEL policy<br/>Audit log records user=alice-dev, tool=github.get_issue
    GW->>App: Request 1h installation token for org/repo
    App-->>GW: Short-lived ghs_... token (contents-read, issues-read)
    GW->>GH: Forward MCP call with Bearer ghs_...
    GH-->>Dev: 200 OK (scoped to installed repos, bot actor in GitHub)
```

### 9.2 Things to Consider: Scoping Down External SaaS MCPs (Human-Driven vs. Autonomous)

- **The coarse-scope trap:** classic user-level OAuth scopes (like GitHub `repo` or broad Jira/Slack scopes) grant access to *everything* that user can touch. A prompt-injected agent inherits that entire blast radius unless constrained.
- **No inbound WIF on most SaaS APIs:** unlike Anthropic and GCP, GitHub and most SaaS APIs do **not** accept inbound OIDC JWTs from Keycloak (SAML SSO gates human login and token authorization, not API Bearer verification).
- **Combine two layers of downscoping:**
  1. **Upstream token scoping (hard boundary at the SaaS):** where supported (e.g. GitHub Apps), mint short-lived installation tokens (`POST /app/installations/{id}/access_tokens`) dynamically narrowed to specific `repositories` and minimal `permissions`.
  2. **Gateway CEL policy (central boundary for *all* SaaS):** `agentgateway` blocks destructive tools (`delete_repo`, `merge_pr`) and can restrict target repos/projects in tool arguments—critical for SaaS tools that only offer coarse user OAuth.

```mermaid
flowchart TD
    Q1{Who is driving<br/>the SaaS MCP call?}
    Q1 -->|Autonomous agent<br/>cron, CI, background worker| Bot["GitHub App Installation Token (ghs_...)<br/>Dynamically scoped to 1 repo + minimal perms<br/>Zero user OAuth, clear bot attribution"]
    Q1 -->|Human developer<br/>Claude Code, Cursor, IDE| Q2{Must SaaS audit log<br/>show the human's name<br/>& enforce per-user ACLs?}
    Q2 -->|Yes| Vault["User OAuth (ghu_...) + Token Vault<br/>agentgateway enforces CEL tool/repo guardrails<br/>SaaS enforces human's exact ACLs"]
    Q2 -->|No, gateway audit<br/>log is sufficient| Sandboxed["Corporate Keycloak JWT -> agentgateway<br/>-> GitHub App (ghs_...) locked to approved repos<br/>Zero user OAuth mess, hard repo sandbox"]
```

| Mode | Recommended Outbound Auth | Downscoping Mechanism | Where Human Is Audited |
|---|---|---|---|
| **Autonomous agent** *(no human)* | GitHub App `ghs_...` (1h, per-repo) | GitHub App `repositories` + `permissions` + gateway CEL | N/A (workload `agent_id` + `sponsor_id`) |
| **Human-driven** *(human attribution required)* | User OAuth `ghu_...` in Token Vault | SaaS per-user ACLs + gateway CEL tool/arg guardrails | Both SaaS audit log and `agentgateway` |
| **Human-driven** *(hard repo sandbox, no OAuth mess)* | GitHub App `ghs_...` (1h, per-repo) | GitHub App `repositories` + gateway CEL | `agentgateway` audit log (`sub` / `user`) |

- **MCP vs. Direct API for autonomous agents:** autonomous workloads often prefer direct REST/CLI/SDK calls (lower latency, no MCP tool-schema token bloat) and adopt MCP mainly when an org wants a single cross-framework governance surface (`mcp.tool.name` policies + audit across Claude, Hermes, LangGraph, and IDE agents). **The identity architecture is identical either way** — `Keycloak JWT → agentgateway (verify + policy + audit) → downscoped internal JWT or external WIF / GitHub App token` works identically across HTTP (`/service-c`), LLM (`/anthropic`), and MCP (`/mcp`).

### 9.3 Live Demo: GitHub Hosted MCP Behind `agentgateway` (`/github-mcp`)

This is the one real third-party SaaS MCP the lab calls. The route is `http://localhost:9090/github-mcp` and the upstream is GitHub's hosted MCP server at `https://api.githubcopilot.com/mcp/`.

**How it works:**

1. The agent (or developer) gets a normal Keycloak JWT (`aud: agentgateway-hop`) and sends it to `/github-mcp`. It never holds a GitHub credential.
2. `agentgateway` verifies the JWT against the realm JWKS (`mcpAuthentication`). A missing or invalid token gets `401` plus a `WWW-Authenticate` pointer to `/.well-known/oauth-protected-resource/github-mcp` (`RFC 9728`).
3. **Layer 1, gateway policy:** `mcpAuthorization` CEL checks *who* (`agent_id == research-jobs`, or group `devs` / `platform-admins`) and *which tool* (`get_file_contents`, `list_issues`, `get_me` only). GitHub exposes 40+ tools, but `tools/list` returns just those 3, and a call to anything else (`create_issue`) is rejected at the gateway and never reaches GitHub.
4. The gateway swaps in the GitHub credential (`backendAuth.key: $GITHUB_MCP_TOKEN`) and forwards to GitHub over TLS. The token lives only in the gateway's environment (`.env`, injected into the `agentgateway` container).
5. **Layer 2, upstream scoping:** the credential is a fine-grained PAT limited to one repository with read-only `Contents` + `Issues`. Even if the CEL rule were wrong, GitHub itself returns `404` for any other repo and refuses writes.

```mermaid
sequenceDiagram
    autonumber
    participant Agent as Agent or Developer
    participant KC as Keycloak (agents-prod)
    participant GW as agentgateway /github-mcp
    participant GH as GitHub Hosted MCP
    Agent->>KC: Client credentials (private_key_jwt)
    KC-->>Agent: JWT (aud agentgateway-hop, agent_id research-jobs)
    Agent->>GW: MCP tools/list + Bearer Keycloak JWT
    GW->>GW: Verify JWT, CEL filters 40+ tools to 3
    GW->>GH: tools/list + Bearer fine-grained PAT
    GH-->>GW: Full tool list
    GW-->>Agent: get_file_contents, get_me, list_issues
    Agent->>GW: tools/call create_issue
    GW-->>Agent: 400 DENY (never leaves the gateway)
    Agent->>GW: tools/call get_file_contents (allowed repo)
    GW->>GH: Forward with PAT
    GH-->>Agent: 200 file contents
    Agent->>GW: tools/call get_file_contents (other private repo)
    GW->>GH: Forward with PAT
    GH-->>Agent: 404 (PAT not scoped to that repo)
```

**Run it:** `python3 scripts/demo-github-mcp.py` (requires `GITHUB_MCP_TOKEN` in `.env`, see [Demo 5](demo-runbook.md))

| Step | Call | Result | Enforced by |
|---|---|---|---|
| 1 | `tools/list` | 3 tools visible | Gateway CEL |
| 2 | `get_file_contents` on the allowed repo | `200 ALLOW` | Both layers pass |
| 3 | `create_issue` on the allowed repo | `400 DENY` | Gateway CEL |
| 4 | `get_file_contents` on a repo outside the PAT | GitHub `404` | Upstream PAT scope |

**Limits of this demo credential:** a single gateway-held PAT means GitHub's audit log shows one identity (the PAT owner) for every caller. Human attribution exists only in the gateway log. PATs are also long-lived compared with 1h tokens. For production, replace the PAT with Pattern B (a GitHub App minting per-request `ghs_...` installation tokens narrowed to the target repo) or Pattern A (per-user `ghu_...` from a Token Vault) when GitHub must enforce each human's own ACLs. The gateway side (JWT verification and CEL) stays the same either way.

---

## 10. Step-Up Elevation vs. Downscoping (`RFC 9470` & Human-in-the-Loop)

Downscoping and step-up move in opposite directions and work together:

| Direction | Standard / Pattern | How it works |
|---|---|---|
| **Downscoping** *(broad → narrow)* | `RFC 8693` Token Exchange | Strip extra audiences/scopes at every downstream hop (`[anthropic, gcp, service-b]` → `service-c` only). Never adds permissions. |
| **Step-Up** *(narrow → temporarily elevated)* | `RFC 9470` OAuth Step-Up / Human-in-the-Loop Approval | Start read-only by default. When a high-risk tool (`deploy_infrastructure`, `delete_repo`) is called, require fresh MFA / passkey (`acr_values`, `max_age=0`) or human sponsor approval to mint a short-lived elevated token for that action only. |

```mermaid
sequenceDiagram
    autonumber
    participant Dev as alice-dev (groups: devs)
    participant GW as agentgateway (:9090)
    participant KC as Keycloak (agents-prod)
    participant MCP as mcp-tools (demo-tools)

    Dev->>GW: tools/call deploy_infrastructure (baseline JWT, no step_up claim)
    GW--xDev: 400 DENY (step-up required)
    Note over Dev,KC: Complete step-up challenge (MFA / passkey / sponsor approval)<br/>Request optional scope: step-up-deploy
    Dev->>KC: POST /token (scope=openid step-up-deploy)
    KC-->>Dev: Short-lived JWT with step_up="deploy_infrastructure"
    Dev->>GW: Retry tools/call deploy_infrastructure (elevated JWT)
    Note over GW: CEL allows: jwt.step_up == 'deploy_infrastructure'
    GW->>MCP: Forward tool call
    MCP-->>Dev: 200 ALLOW (DEPLOY EXECUTED)
```

In our live stack, `step-up-deploy` is an **optional client scope** on `dev-cli` in Keycloak that injects `step_up: "deploy_infrastructure"`, enforced by `agentgateway`'s `mcpAuthorization` CEL rule (`has(jwt.step_up) && jwt.step_up == 'deploy_infrastructure'`).

---

## 11. Advanced Patterns to Know

### 11.1 MCP OAuth Discovery (`RFC 9728` Protected Resource Metadata — live on `agentgateway`)

Off-the-shelf MCP clients (Claude Desktop, Cursor, IDEs) don't need hardcoded IDP URLs. Our `/mcp` route uses `agentgateway`'s native `mcpAuthentication` policy to implement `RFC 9728`:

```mermaid
sequenceDiagram
    autonumber
    participant C as MCP Client (unauthenticated)
    participant GW as agentgateway (:9090)
    participant KC as Keycloak (agents-prod)

    C->>GW: POST /mcp (no Bearer token)
    GW-->>C: 401 Unauthorized<br/>WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp"
    C->>GW: GET /.well-known/oauth-protected-resource/mcp
    GW-->>C: 200 JSON (authorization_servers: [Keycloak], scopes_supported: [openid, step-up-deploy])
    C->>KC: Run OAuth / OIDC login against discovered authorization_server
    KC-->>C: Access token (aud: agentgateway-hop)
    C->>GW: Retry POST /mcp (Authorization: Bearer <token>)
```

### 11.2 Other production patterns (beyond this lab)

| Pattern | Standard / Tech | Problem it solves |
|---|---|---|
| **Sender-Constrained Tokens** | `DPoP` (`RFC 9449`) / `mTLS` (`RFC 8705`) | Prevents replay of a stolen Bearer JWT during its TTL by binding the token (`cnf` claim) to the caller's private key or client TLS cert. |
| **Zero-Secret Workload Attestation** | `SPIFFE` / `SPIRE` | Eliminates long-lived workload private keys on disk (like `research-jobs.key`) by attesting hosts/pods and auto-rotating short-lived X.509/JWT-SVIDs. |
| **Ephemeral Per-Task Sub-Agent Delegation** | Task-scoped short-lived JWTs | Limits prompt-injection blast radius when an orchestrator spawns a worker/sub-agent by minting a single-task, narrowly scoped token (`task_id`, specific repo, 5-min TTL) instead of sharing the parent's broad token. |

---

## 12. Production Provisioning & User Experience

This lab is provisioned by hand: a bootstrap script, hand-made users, pasted JWKS, a gateway config edited in place, and a PAT in `.env`. In production that work moves into one-time platform setup, configuration reviewed through pull requests, and identity supplied by the runtime. The runtime path stays the same: **Keycloak token → gateway verifies and applies policy → narrowed internal token, external federation, or a minted SaaS token.** Production changes how that path gets set up. The path itself doesn't change.

### 12.1 Who does what

| Persona | One-time setup | Day-to-day experience | Never touches |
|---|---|---|---|
| **Platform / security team** | IdP federation to Okta/Entra, gateway deployment, GitHub App install, vault/KMS, policy repo + CI | Reviews pull requests to the agent registry and gateway policy | Individual user or agent credentials |
| **Developer** (Claude Code, IDE) | Adds one MCP URL (e.g. `https://mcp-gateway.example.com/github-mcp`) | Browser SSO on first call, sees only the tools allowed for their groups, MFA or approval for elevated tools | API keys, PATs, client secrets |
| **Agent owner** | Opens one pull request to the agent registry (name, sponsor, audiences, tools) | Deploys the agent. Identity comes from the runtime platform | Private key files, static API keys |
| **HR / IT offboarding** | — | Deactivates the user in the corporate IdP | Per-app cleanup (access stops at the gateway) |

### 12.2 Developer first-connect flow

The client discovers how to log in from the gateway (`RFC 9728`). Nothing is configured on the developer machine except the MCP URL.

```mermaid
sequenceDiagram
    autonumber
    participant Dev as Developer (Claude Code / IDE)
    participant GW as Corporate MCP Gateway
    participant KC as Keycloak (brokered to Okta / Entra)
    participant V as Token Vault (Pattern A only)
    participant GH as GitHub
    Dev->>GW: MCP call (no token yet)
    GW-->>Dev: 401 + resource_metadata URL
    Dev->>GW: GET /.well-known/oauth-protected-resource
    GW-->>Dev: authorization_servers = [Keycloak]
    Dev->>KC: Browser SSO (usually already signed in)
    KC-->>Dev: Access token (groups from SCIM-synced directory)
    Dev->>GW: Retry MCP call with Bearer token
    GW->>GW: Verify JWT, CEL filters tools by group
    GW->>V: Fetch per-user GitHub token (consent once, then silent refresh)
    V-->>GW: ghu_ token (or gateway mints ghs_ via GitHub App in Pattern B)
    GW->>GH: Forward call with GitHub token
    GH-->>Dev: Result (developer never sees a GitHub credential)
```

### 12.3 Agent onboarding flow (registry as code)

```mermaid
flowchart LR
    PR["Agent owner opens PR<br/>agents/research-jobs.yaml<br/>sponsor, audiences, tools"] --> Review["Platform/security review<br/>+ CI policy tests<br/>agentgateway --validate-only"]
    Review -->|merge| Apply["CI applies<br/>Keycloak client + scopes (Terraform)<br/>gateway policy rollout"]
    Apply --> Runtime["Agent runs on platform<br/>K8s SA token / cloud WIF / SPIFFE SVID<br/>no key files"]
    Runtime -->|private_key_jwt or federated JWT| KC["Keycloak"]
    KC --> GW["Gateway enforces<br/>agent_id + sponsor_id policy"]
    Retire["Delete registry entry"] -->|CI| Revoked["Client disabled, policy removed"]
```

An example registry entry:

```yaml
# agents/research-jobs.yaml
agent_id: research-jobs
sponsor: data-platform-team
runtime_identity: k8s:namespace/research/serviceaccount/research-jobs
audiences: [service-c, https://api.anthropic.com]
mcp:
  github-mcp:
    tools: [get_file_contents, list_issues]
    repos: [example-org/research-data]
  internal-mcp:
    tools: [gcp-storage-read]
token_ttl_seconds: 300
```

### 12.4 Lab step → production equivalent

| Lab (manual) | Production |
|---|---|
| `bootstrap.sh` / provisioning script builds realm, clients, users | Realm as code (Terraform Keycloak provider or `keycloak-config-cli`) applied by CI |
| Hand-created `alice-dev` / `bob-admin` and groups | Keycloak brokered to Okta/Entra, users and groups synced via SCIM/LDAP. Nobody creates users |
| Generated RSA keypairs + pasted inline JWKS per agent | Runtime-issued identity (Kubernetes SA tokens, cloud workload identity, SPIFFE/SPIRE). Where keys remain, Keycloak reads a `jwks_url` so rotation is automatic |
| Edited gateway `config.yaml` in place | Policy in Git, CI runs `agentgateway --validate-only` + CEL policy tests, controller or GitOps rollout |
| GitHub fine-grained PAT in `.env` | GitHub App installed once by an org admin. App private key in vault/KMS, gateway mints 1h per-repo `ghs_` tokens per request (Pattern B) or vault holds per-user `ghu_` tokens (Pattern A) |
| Anthropic federation rule created in the Console | Still one-time admin setup per service account, scripted where the vendor exposes an API |
| Step-up = requesting an optional scope | Step-up gated by MFA (WebAuthn, `acr`/`amr` claims) or an approval workflow (Slack / ServiceNow) with a short TTL |
| Revocation = toggling a client in the admin UI | HR offboarding in the corporate IdP disables the user everywhere, gateway policy kill switch for agents, short token TTLs bound the residual window |
| Self-signed dev CA | Corporate PKI / ACME certificates on stable DNS names |

### 12.5 Things to get right

- **Source of truth:** the agent registry is the inventory. Every agent has an owner, a human sponsor, and an expiry/review date. Agents without a sponsor don't get clients.
- **Short TTLs over revocation lists:** 5-minute access tokens make offboarding and kill switches effective without distributed revocation checks.
- **Audit joins:** log `sub`, `agent_id`, `sponsor_id`, tool name, and upstream credential type at the gateway. When the SaaS sees only a bot identity (Pattern B), the gateway log is the attribution record.
- **Policy tests in CI:** treat CEL rules like code, with allow/deny fixtures per persona (as the lab's demo scripts do) run on every pull request.
