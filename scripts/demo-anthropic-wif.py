#!/usr/bin/env python3
"""Demo 4 (optional, BYO Anthropic Console): External Federation (RFC 7523 jwt-bearer) with Inline JWKS."""
import json
import sys
import urllib.request

from jwt_helper import ROOT, load_env, mint_workload_jwt


def main():
    if "--print-inline-jwks" in sys.argv:
        jwks = json.loads((ROOT / "gateway-config/jwks.json").read_text())
        sig_keys = [k for k in jwks["keys"] if k.get("use") == "sig"]
        print(json.dumps(sig_keys, indent=2))
        return

    env = load_env()
    required = [
        "ANTHROPIC_FEDERATION_RULE_ID",
        "ANTHROPIC_ORG_ID",
        "ANTHROPIC_SERVICE_ACCOUNT_ID",
        "ANTHROPIC_WORKSPACE_ID",
    ]
    missing = [k for k in required if not env.get(k)]
    if missing:
        print("Missing optional Anthropic WIF variables in .env:", ", ".join(missing))
        print("1. Print your local realm's Inline JWKS array:")
        print("     python3 scripts/demo-anthropic-wif.py --print-inline-jwks")
        print("2. Configure an OIDC Issuer (https://localhost:8443/realms/agents-prod) + Federation Rule in Claude Console.")
        print("3. Set the 4 ANTHROPIC_* IDs in .env and re-run this script.")
        sys.exit(1)

    kc_jwt = mint_workload_jwt("research-jobs")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/oauth/token",
        data=json.dumps({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": kc_jwt,
            "federation_rule_id": env["ANTHROPIC_FEDERATION_RULE_ID"],
            "organization_id": env["ANTHROPIC_ORG_ID"],
            "service_account_id": env["ANTHROPIC_SERVICE_ACCOUNT_ID"],
            "workspace_id": env["ANTHROPIC_WORKSPACE_ID"],
        }).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        tok = json.loads(r.read().decode())
    print(f"WIF token minted: token_type={tok.get('token_type')} expires_in={tok.get('expires_in')} scope={tok.get('scope')}")

    msg_req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 24,
            "messages": [{"role": "user", "content": "Reply with: WIF_OK"}],
        }).encode(),
        headers={
            "Authorization": f"Bearer {tok['access_token']}",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(msg_req, timeout=30) as r:
        msg = json.loads(r.read().decode())
    print(f"Anthropic /v1/messages: id={msg['id']} text={msg['content'][0]['text']}")


if __name__ == "__main__":
    main()
