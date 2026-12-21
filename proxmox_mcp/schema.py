"""Schema-driven generic Proxmox API access.

Parses the API schema served by the user's own cluster
(/pve-docs/api-viewer/apidoc.js), cached in memory and on disk, with a local
file fallback via PROXMOX_APIDOC_PATH. The schema is never bundled.
"""

import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from proxmox_mcp.auth import _host_port
from proxmox_mcp.errors import ProxmoxError

SCHEMA_PATH_TEMPLATE = "/pve-docs/api-viewer/apidoc.js"
CACHE_DIR_NAME = "proxmox-mcp"
CACHE_MAX_AGE_SECONDS = 7 * 24 * 3600

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.:@!=+\-]+$")
PLACEHOLDER_RE = re.compile(r"^\{([^{}]+)\}$")

_MEMORY_CACHE: list[dict] | None = None


@dataclass(frozen=True)
class Endpoint:
    """One method on one endpoint template path."""

    path: str
    method: str
    description: str
    params: dict
    permission: str
    returns: dict


def _verify_ssl() -> bool:
    return os.environ.get("PROXMOX_VERIFY_SSL", "true").strip().lower() == "true"


def _parse_apidoc_text(text: str) -> list[dict]:
    """Parse either an already-extracted JSON array or a full apidoc.js file."""
    stripped = text.strip()
    if stripped.startswith("["):
        data = json.loads(stripped)
    else:
        idx = text.find("apiSchema")
        if idx == -1:
            raise ProxmoxError("Cannot parse apidoc.js: no 'apiSchema' marker found")
        eq = text.find("=", idx)
        if eq == -1:
            raise ProxmoxError("Cannot parse apidoc.js: no '=' after 'apiSchema'")
        start = eq + 1
        while start < len(text) and text[start] in " \t\r\n":
            start += 1
        try:
            data, _ = json.JSONDecoder().raw_decode(text, start)
        except ValueError as exc:
            raise ProxmoxError(f"Cannot parse apidoc.js: {exc}") from exc
    if not isinstance(data, list):
        raise ProxmoxError("Cannot parse apidoc.js: expected a JSON array")
    return data


def _parse_apidoc_file(path: Path) -> list[dict]:
    try:
        text = path.read_text()
    except OSError as exc:
        raise ProxmoxError(f"Cannot read PROXMOX_APIDOC_PATH file {path}: {exc}") from exc
    return _parse_apidoc_text(text)


def _disk_cache_path(host: str) -> Path:
    cache_home = os.environ.get("XDG_CACHE_HOME")
    base = Path(cache_home) if cache_home else Path.home() / ".cache"
    return base / CACHE_DIR_NAME / f"apidoc-{host}.json"


def _write_disk_cache(path: Path, data: list[dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        path.chmod(0o600)
    except OSError:
        # A cache write failure is not fatal; the fetched schema is used as-is.
        pass


def load_schema() -> list[dict]:
    """Load the Proxmox API schema, with env-var, in-memory, disk, then network order."""
    env_path = os.environ.get("PROXMOX_APIDOC_PATH")
    if env_path:
        return _parse_apidoc_file(Path(env_path))

    global _MEMORY_CACHE
    if _MEMORY_CACHE is not None:
        return _MEMORY_CACHE

    try:
        host, port = _host_port()
    except ValueError as exc:
        raise ProxmoxError(
            f"Cannot load the Proxmox API schema: {exc}. "
            "Set PROXMOX_APIDOC_PATH to a local apidoc.js as a fallback."
        ) from exc

    cache_path = _disk_cache_path(host)
    try:
        if (
            cache_path.exists()
            and (time.time() - cache_path.stat().st_mtime) < CACHE_MAX_AGE_SECONDS
        ):
            data = json.loads(cache_path.read_text())
            if isinstance(data, list):
                _MEMORY_CACHE = data
                return data
    except (OSError, json.JSONDecodeError):
        pass  # Fall through to the network fetch.

    url = f"https://{host}:{port}{SCHEMA_PATH_TEMPLATE}"
    try:
        resp = requests.get(url, verify=_verify_ssl(), timeout=30)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise ProxmoxError(
            f"Cannot load the Proxmox API schema from {url}: {exc}. "
            "Set PROXMOX_APIDOC_PATH to a local apidoc.js as a fallback."
        ) from exc

    data = _parse_apidoc_text(resp.text)
    _write_disk_cache(cache_path, data)
    _MEMORY_CACHE = data
    return data


def _iter_nodes(node: dict) -> Iterator[dict]:
    yield node
    for child in node.get("children") or []:
        yield from _iter_nodes(child)


def _render_permission(perm: dict | None) -> str:
    if not isinstance(perm, dict):
        return "see description: (none)"
    check = perm.get("check")
    if check is not None:
        return json.dumps(check)
    desc = perm.get("description") or perm.get("user") or "(none)"
    return f"see description: {desc}"


def iter_endpoints() -> Iterator[Endpoint]:
    """Yield one Endpoint per method on every node that defines methods."""
    for top in load_schema():
        for node in _iter_nodes(top):
            path = node.get("path")
            if not path:
                continue
            info = node.get("info") or {}
            for method, method_info in info.items():
                method_info = method_info or {}
                params = (method_info.get("parameters") or {}).get("properties") or {}
                yield Endpoint(
                    path=path,
                    method=method.upper(),
                    description=method_info.get("description", ""),
                    params=params,
                    permission=_render_permission(method_info.get("permissions")),
                    returns=method_info.get("returns") or {},
                )


def _template_paths() -> list[str]:
    seen: set[str] = set()
    paths: list[str] = []
    for endpoint in iter_endpoints():
        if endpoint.path not in seen:
            seen.add(endpoint.path)
            paths.append(endpoint.path)
    return paths


def _placeholder_names(template: str) -> list[str]:
    names = []
    for seg in template.split("/"):
        match = PLACEHOLDER_RE.match(seg)
        if match:
            names.append(match.group(1))
    return names


def match_path(concrete: str) -> tuple[str, dict[str, str]]:
    """Map a concrete path to its template and the path-placeholder values."""
    concrete = normalise_path(concrete)
    concrete_segments = concrete.split("/")
    best: tuple[int, str, dict[str, str]] | None = None
    for template in _template_paths():
        template_segments = template.split("/")
        if len(template_segments) != len(concrete_segments):
            continue
        params: dict[str, str] = {}
        literals = 0
        ok = True
        for t_seg, c_seg in zip(template_segments, concrete_segments, strict=False):
            match = PLACEHOLDER_RE.match(t_seg)
            if match:
                params[match.group(1)] = c_seg
            elif t_seg == c_seg:
                literals += 1
            else:
                ok = False
                break
        if not ok:
            continue
        if best is None or literals > best[0]:
            best = (literals, template, params)
        elif best is not None and literals == best[0] and best[1] != template:
            raise ProxmoxError(
                f"Ambiguous API path {concrete!r}: matches {best[1]!r} and {template!r}"
            )
    if best is None:
        raise ProxmoxError(f"Unknown API path {concrete!r}")
    return best[1], best[2]


def get_endpoint(template_path: str, method: str) -> Endpoint:
    """Return the Endpoint for a template path and method."""
    template_path = normalise_path(template_path, allow_placeholders=True)
    method = method.upper()
    methods: list[str] = []
    for endpoint in iter_endpoints():
        if endpoint.path != template_path:
            continue
        methods.append(endpoint.method)
        if endpoint.method == method:
            return endpoint
    available = ", ".join(sorted(set(methods))) or "(none)"
    raise ProxmoxError(
        f"Method {method} is not defined for {template_path!r}. Available methods: {available}"
    )


def normalise_path(path: str, *, allow_placeholders: bool = False) -> str:
    """Validate and normalise an API path.

    With allow_placeholders=False the path must be concrete; with True,
    {segment} placeholders are allowed.
    """
    if not isinstance(path, str) or not path.strip():
        raise ProxmoxError("Path must be a non-empty string")
    path = path.strip()
    if path.startswith("/api2/json"):
        path = path[len("/api2/json") :]
    if not path.startswith("/"):
        raise ProxmoxError(f"Path must start with '/': {path!r}")
    if "?" in path or "#" in path or "\\" in path:
        raise ProxmoxError(f"Path contains forbidden characters '?', '#' or '\\\\': {path!r}")
    if any(c.isspace() for c in path):
        raise ProxmoxError(f"Path contains whitespace: {path!r}")
    path = path.rstrip("/")
    if path == "":
        raise ProxmoxError("Path must not be empty")
    segments = path.lstrip("/").split("/")
    if any(seg == "" for seg in segments):
        raise ProxmoxError(f"Path contains an empty segment: {path!r}")
    if any(seg in (".", "..") for seg in segments):
        raise ProxmoxError(f"Path must not contain '.' or '..' segments: {path!r}")
    for seg in segments:
        if allow_placeholders and PLACEHOLDER_RE.match(seg):
            continue
        if not _SEGMENT_RE.match(seg):
            raise ProxmoxError(f"Path segment {seg!r} contains forbidden characters")
    return "/" + "/".join(segments)


def validate_params(endpoint: Endpoint, params: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and clean the non-path params for an endpoint.

    Path placeholders are excluded (they come from the path). Unknown keys,
    missing required keys and enum violations are errors. integer/number/
    boolean values are coerced; booleans become 0/1, as Proxmox wants.
    """
    placeholder_names = set(_placeholder_names(endpoint.path))
    props = endpoint.params
    params = dict(params or {})

    cleaned: dict[str, Any] = {}
    for name, value in params.items():
        if name in placeholder_names:
            continue  # Path params come from the path.
        if name not in props:
            raise ProxmoxError(
                f"Unknown parameter {name!r} for {endpoint.path}. "
                f"Valid parameters: {', '.join(sorted(props)) or '(none)'}"
            )
        prop = props[name]
        ptype = prop.get("type")
        coerced: Any
        if ptype == "boolean":
            if (
                isinstance(value, bool)
                or isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                coerced = 1 if value else 0
            elif isinstance(value, str):
                v = value.strip().lower()
                if v in ("true", "1", "yes"):
                    coerced = 1
                elif v in ("false", "0", "no"):
                    coerced = 0
                else:
                    raise ProxmoxError(f"Invalid boolean value for parameter {name!r}: {value!r}")
            else:
                raise ProxmoxError(f"Invalid boolean value for parameter {name!r}: {value!r}")
        elif ptype == "integer":
            if isinstance(value, bool):
                raise ProxmoxError(f"Invalid integer value for parameter {name!r}: {value!r}")
            try:
                coerced = int(value)
            except (TypeError, ValueError) as exc:
                raise ProxmoxError(
                    f"Invalid integer value for parameter {name!r}: {value!r}"
                ) from exc
        elif ptype == "number":
            if isinstance(value, bool):
                raise ProxmoxError(f"Invalid number value for parameter {name!r}: {value!r}")
            try:
                coerced = float(value)
            except (TypeError, ValueError) as exc:
                raise ProxmoxError(
                    f"Invalid number value for parameter {name!r}: {value!r}"
                ) from exc
        else:
            coerced = value
        enum = prop.get("enum")
        if enum and value not in enum and coerced not in enum:
            allowed = ", ".join(str(e) for e in enum)
            raise ProxmoxError(
                f"Invalid value for parameter {name!r}: {value!r} (allowed: {allowed})"
            )
        cleaned[name] = coerced

    for name, prop in props.items():
        if name in placeholder_names:
            continue
        if not prop.get("optional") and name not in cleaned:
            raise ProxmoxError(f"Missing required parameter {name!r} for {endpoint.path}")

    return cleaned


def concretise(template: str, params: dict[str, str]) -> str:
    """Replace path placeholders in a template with concrete values.

    Every value must match _SEGMENT_RE and must not be "." or "..".
    """
    out = []
    for seg in template.split("/"):
        match = PLACEHOLDER_RE.match(seg)
        if match:
            name = match.group(1)
            if name not in params:
                raise ProxmoxError(f"Missing path parameter {name!r} for {template!r}")
            value = str(params[name])
            if value in (".", "..") or not _SEGMENT_RE.match(value):
                raise ProxmoxError(f"Invalid path parameter {name!r} for {template!r}: {value!r}")
            out.append(value)
        else:
            out.append(seg)
    return "/".join(out)
