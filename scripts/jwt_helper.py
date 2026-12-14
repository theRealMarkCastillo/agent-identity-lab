"""Zero-dependency RS256 JWT + JWKS helper using Python stdlib + openssl CLI."""
import base64
import hashlib
import json
import re
import subprocess
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN_URL = "https://localhost:8443/realms/agents-prod/protocol/openid-connect/token"
CA_CERT = str(ROOT / "certs/ca.crt")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def load_env() -> dict:
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def pubkey_to_jwk(pub_pem_path: Path) -> dict:
    """Convert an RSA public key PEM into a JWK dict with RFC 7638 thumbprint kid."""
    txt = subprocess.check_output(
        ["openssl", "rsa", "-pubin", "-in", str(pub_pem_path), "-text", "-noout"],
        text=True,
    )
    m_mod = re.search(r"Modulus:\s*\n((?:\s+[0-9a-fA-F:]+\n)+)", txt)
    m_exp = re.search(r"Exponent:\s*(\d+)", txt)
    if not m_mod or not m_exp:
        raise RuntimeError(f"Could not parse RSA public key: {pub_pem_path}")
    hex_str = re.sub(r"[^0-9a-fA-F]", "", m_mod.group(1))
    mod_bytes = bytes.fromhex(hex_str).lstrip(b"\x00")
    exp_int = int(m_exp.group(1))
    exp_bytes = exp_int.to_bytes((exp_int.bit_length() + 7) // 8, "big")
    n_b64 = b64u(mod_bytes)
    e_b64 = b64u(exp_bytes)
    thumb = json.dumps({"e": e_b64, "kty": "RSA", "n": n_b64}, separators=(",", ":"), sort_keys=True).encode()
    kid = b64u(hashlib.sha256(thumb).digest())
    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": n_b64, "e": e_b64}


def sign_rs256_jwt(payload: dict, key_path: Path, kid: str) -> str:
    hdr = b64u(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode())
    body = b64u(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{hdr}.{body}".encode("ascii")
    sig = subprocess.check_output(
        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
        input=signing_input,
    )
    return f"{hdr}.{body}.{b64u(sig)}"


def decode_jwt_payload(token: str) -> dict:
    p = token.split(".")[1]
    p += "=" * (-len(p) % 4)
    return json.loads(base64.urlsafe_b64decode(p))


def mint_client_assertion(client_id: str, key_path: Path, jwks_path: Path) -> str:
    jwks = json.loads(jwks_path.read_text())
    kid = jwks["keys"][0]["kid"]
    now = int(time.time())
    payload = {
        "iss": client_id,
        "sub": client_id,
        "aud": "https://localhost:8443/realms/agents-prod",
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + 60,
    }
    return sign_rs256_jwt(payload, key_path, kid)


def mint_workload_jwt(client_id: str = "research-jobs") -> str:
    key_path = ROOT / "keys" / client_id / f"{client_id}.key"
    jwks_path = ROOT / "keys" / client_id / f"{client_id}-jwks.json"
    assertion = mint_client_assertion(client_id, key_path, jwks_path)
    raw = subprocess.check_output(
        [
            "curl", "-sS", "--fail-with-body",
            "--cacert", CA_CERT,
            "-X", "POST", TOKEN_URL,
            "-d", "grant_type=client_credentials",
            "-d", "client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "--data-urlencode", f"client_assertion={assertion}",
        ],
        text=True,
    )
    return json.loads(raw)["access_token"]
