"""Denylist and redaction for generic API access.

The generic tools reach endpoints the curated tools do not. Some of those
endpoints return tickets/secrets or run arbitrary commands; they are refused
here, and their responses are redacted before they reach the model.
"""

import re
from typing import Any

from proxmox_mcp.errors import ProxmoxError

# (regex on the template path, methods the rule applies to; None = all methods)
DENY_PATTERNS = [
    (re.compile(r"^/access/ticket$"), None),
    (re.compile(r"/vncproxy$"), None),
    (re.compile(r"/termproxy$"), None),
    (re.compile(r"/spiceproxy$"), None),
    (re.compile(r"/vncwebsocket$"), None),
    (re.compile(r"/mtunnel"), None),
    (re.compile(r"/mtunnelwebsocket$"), None),
    (re.compile(r"/agent/exec$"), None),
    (re.compile(r"/agent/exec-status$"), None),
    (re.compile(r"/agent/file-write$"), None),
    (re.compile(r"/agent/file-read$"), None),
    (re.compile(r"^/nodes/\{node\}/execute$"), None),
    (re.compile(r"^/access/password$"), None),
    # Token creation returns the secret.
    (re.compile(r"^/access/users/\{userid\}/token/\{tokenid\}$"), {"POST", "PUT"}),
    (re.compile(r"^/access/tfa"), None),
]


def is_allowed(template: str, method: str) -> bool:
    """Return True if the endpoint is allowed through this server."""
    method = method.upper()
    for pattern, methods in DENY_PATTERNS:
        if pattern.search(template) and (methods is None or method in methods):
            return False
    return True


def check_allowed(template: str, method: str) -> None:
    """Raise ProxmoxError if the endpoint is not available through this server."""
    if not is_allowed(template, method):
        raise ProxmoxError(
            f"Refused: {template} is not available through this server "
            "(returns secrets or runs arbitrary commands)."
        )


_FIXED_SECRET_KEYS = {
    "ticket",
    "csrfpreventiontoken",
    "password",
    "secret",
    "private-key",
    "privkey",
    "private_key",
}


def _is_secret_key(key: Any) -> bool:
    """Return True if a dict key is a secret (case-insensitive)."""
    if not isinstance(key, str):
        return False
    k = key.lower()
    if k in _FIXED_SECRET_KEYS:
        return True
    return k.endswith("password") or k.endswith("secret")


def redact(obj: Any) -> Any:
    """Recursively replace secret values with '<redacted>'.

    Applies to dict keys (case-insensitive): ticket, CSRFPreventionToken,
    password, secret, private-key/privkey/private_key and any key ending
    with "password" or "secret"; 'value' when the same dict has tokenid or
    full-tokenid; 'key' when the same dict has type == "wireguard". A secret
    key is redacted even when its value is a dict or list.
    """
    if isinstance(obj, dict):
        keys_lower = {str(k).lower() for k in obj}
        result = {}
        for key, value in obj.items():
            key_lower = str(key).lower()
            if _is_secret_key(key):
                result[key] = "<redacted>"
                continue
            if key_lower == "value" and ("tokenid" in keys_lower or "full-tokenid" in keys_lower):
                result[key] = "<redacted>"
                continue
            if key_lower == "key" and str(obj.get("type")).lower() == "wireguard":
                result[key] = "<redacted>"
                continue
            result[key] = redact(value)
        return result
    if isinstance(obj, list):
        return [redact(item) for item in obj]
    return obj
