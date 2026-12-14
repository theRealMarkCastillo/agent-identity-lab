#!/usr/bin/env python3
"""Demo 1: Direct internal RFC 8693 token exchange (downscoping research-jobs -> service-b -> service-c)."""
import json
import subprocess

from jwt_helper import (
    CA_CERT,
    ROOT,
    TOKEN_URL,
    decode_jwt_payload,
    mint_client_assertion,
    mint_workload_jwt,
)


def verify_aud(claims: dict, expected_aud: str) -> str:
    aud = claims.get("aud")
    aud_list = aud if isinstance(aud, list) else ([aud] if aud else [])
    if expected_aud in aud_list:
        return f"200 ALLOW (caller agent_id={claims.get('agent_id')}, sponsor={claims.get('sponsor_id')})"
    return f"403 DENY (aud={aud_list}, expected {expected_aud})"


def main():
    broad_jwt = mint_workload_jwt("research-jobs")
    broad = decode_jwt_payload(broad_jwt)
    print(
        "1) Broad token (research-jobs):",
        json.dumps({k: broad.get(k) for k in ("azp", "aud", "agent_id", "sponsor_id")}),
    )

    sb_assertion = mint_client_assertion(
        "service-b",
        ROOT / "keys/service-b/service-b.key",
        ROOT / "keys/service-b/service-b-jwks.json",
    )
    raw = subprocess.check_output(
        [
            "curl", "-sS", "--fail-with-body",
            "--cacert", CA_CERT,
            "-X", "POST", TOKEN_URL,
            "-d", "grant_type=urn:ietf:params:oauth:grant-type:token-exchange",
            "-d", f"subject_token={broad_jwt}",
            "-d", "subject_token_type=urn:ietf:params:oauth:token-type:access_token",
            "-d", "requested_token_type=urn:ietf:params:oauth:token-type:access_token",
            "-d", "audience=service-c",
            "-d", "client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "--data-urlencode", f"client_assertion={sb_assertion}",
        ],
        text=True,
    )
    narrow_jwt = json.loads(raw)["access_token"]
    narrow = decode_jwt_payload(narrow_jwt)
    print(
        "2) Narrowed token (exchanged by service-b):",
        json.dumps({k: narrow.get(k) for k in ("azp", "aud", "agent_id", "sponsor_id")}),
    )
    print("3) Verifier checks:")
    r_c = verify_aud(narrow, "service-c")
    r_a = verify_aud(narrow, "https://api.anthropic.com")
    print("   -> service-c:", r_c)
    print("   -> https://api.anthropic.com:", r_a)
    assert r_c.startswith("200") and r_a.startswith("403")


if __name__ == "__main__":
    main()
