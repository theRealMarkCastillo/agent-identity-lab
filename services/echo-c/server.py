"""Minimal downstream service that echoes decoded JWT claims received from the gateway."""
import base64
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


class EchoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        claims = {}
        if auth.startswith("Bearer ") and auth.count(".") == 2:
            payload = auth.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
        body = json.dumps(
            {
                "received_by": "service-c (echo-c)",
                "path": self.path,
                "azp": claims.get("azp"),
                "aud": claims.get("aud"),
                "agent_id": claims.get("agent_id"),
                "sponsor_id": claims.get("sponsor_id"),
                "preferred_username": claims.get("preferred_username"),
                "groups": claims.get("groups"),
                "sub": claims.get("sub"),
            },
            indent=2,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 18080), EchoHandler).serve_forever()
