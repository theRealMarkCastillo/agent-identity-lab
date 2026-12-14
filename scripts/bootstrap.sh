#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "=== 1/5 Generating local .env (if missing) ==="
if [ ! -f .env ]; then
  gen() { openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 28; }
  cat > .env <<EOF
POSTGRES_PASSWORD=$(gen)
KC_ADMIN_PASSWORD=$(gen)
SESSION_KEY=$(openssl rand -hex 32)
AGENTGATEWAY_CLIENT_SECRET=$(gen)
DEV_CLI_SECRET=$(gen)
DEMO_USER_PASSWORD=DemoUser-2026!
EOF
  chmod 600 .env
  echo "Created .env with random local secrets."
fi

echo "=== 2/5 Generating dev TLS CA + localhost certificate (if missing) ==="
mkdir -p certs
if [ ! -f certs/server.crt ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -keyout certs/ca.key -out certs/ca.crt \
    -subj "/CN=agent-identity-lab-dev-ca" 2>/dev/null
  cat > certs/san.cnf <<EOF
[req]
distinguished_name = dn
req_extensions = v3_req
prompt = no
[dn]
CN = localhost
[v3_req]
subjectAltName = DNS:localhost,IP:127.0.0.1
EOF
  openssl req -newkey rsa:2048 -nodes \
    -keyout certs/server.key -out certs/server.csr \
    -config certs/san.cnf 2>/dev/null
  openssl x509 -req -in certs/server.csr -CA certs/ca.crt -CAkey certs/ca.key -CAcreateserial \
    -out certs/server.crt -days 3650 -extfile certs/san.cnf -extensions v3_req 2>/dev/null
  rm -f certs/server.csr certs/san.cnf certs/ca.srl
  chmod 644 certs/ca.crt certs/server.crt
  chmod 644 certs/server.key
  echo "Generated certs/ca.crt and certs/server.crt for localhost."
fi

echo "=== 3/5 Generating workload RSA keypairs + JWKS (research-jobs, service-b) ==="
for client in research-jobs service-b; do
  mkdir -p "keys/$client"
  if [ ! -f "keys/$client/$client.key" ]; then
    openssl genrsa -out "keys/$client/$client.key" 2048 2>/dev/null
    openssl rsa -in "keys/$client/$client.key" -pubout -out "keys/$client/$client.pub" 2>/dev/null
    chmod 600 "keys/$client/$client.key"
  fi
  python3 -c "
import json
from pathlib import Path
from scripts.jwt_helper import pubkey_to_jwk
jwk = pubkey_to_jwk(Path('keys/$client/$client.pub'))
Path('keys/$client/$client-jwks.json').write_text(json.dumps({'keys': [jwk]}, indent=2) + '\n')
"
done

echo "=== 4/5 Starting Postgres + Keycloak and provisioning agents-prod realm ==="
mkdir -p gateway-config
if [ ! -f gateway-config/jwks.json ]; then
  echo '{"keys":[]}' > gateway-config/jwks.json
fi
docker compose up -d postgres keycloak

echo "Waiting for Keycloak on https://localhost:8443 ..."
for i in $(seq 1 45); do
  code=$(curl -s --cacert certs/ca.crt -o /dev/null -w "%{http_code}" https://localhost:8443/realms/master/.well-known/openid-configuration || true)
  if [ "$code" = "200" ]; then
    break
  fi
  sleep 2
done
[ "${code:-0}" = "200" ] || { echo "Keycloak did not become ready on :8443"; exit 1; }

python3 scripts/provision_keycloak.py

echo "Exporting realm signing JWKS to gateway-config/jwks.json ..."
curl -sS --cacert certs/ca.crt https://localhost:8443/realms/agents-prod/protocol/openid-connect/certs \
  | python3 -c "import json,sys; d=json.load(sys.stdin); print(json.dumps({'keys':[k for k in d['keys'] if k.get('use')=='sig']}, indent=2))" \
  > gateway-config/jwks.json

echo "=== 5/5 Building and starting echo-c, mcp-tools, and agentgateway ==="
docker compose up -d --build echo-c mcp-tools agentgateway
docker compose restart agentgateway
sleep 2
docker compose ps

echo ""
echo "Bootstrap complete! Run the demos:"
echo "  python3 scripts/demo-downscope.py"
echo "  python3 scripts/demo-gateway.py"
echo "  python3 scripts/demo-human-obo.py"
