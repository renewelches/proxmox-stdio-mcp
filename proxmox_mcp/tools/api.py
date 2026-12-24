"""Schema-driven generic Proxmox API access.

Curated tools (get_node_status, guest_power_off, ...) are preferred when they exist;
these tools reach every other endpoint through the schema served by the
cluster's own api-viewer.
"""

import json
from typing import Any, Literal

import anyio
from mcp.server.mcpserver import Context, MCPServer
from proxmoxer.core import ResourceException

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import READ, destructive, require_confirmation
from proxmox_mcp.errors import ProxmoxError, format_permission_error, handle_proxmox_error
from proxmox_mcp.formatting import format_response
from proxmox_mcp.safety import check_allowed, is_allowed, redact
from proxmox_mcp.schema import (
    PLACEHOLDER_RE,
    concretise,
    get_endpoint,
    iter_endpoints,
    load_schema,
    match_path,
    normalise_path,
    validate_params,
)


def _first_line(text: str, limit: int = 160) -> str:
    line = text.splitlines()[0] if text.splitlines() else ""
    return line[:limit]


def _resolve_template(path: str) -> str:
    """Resolve a template or concrete path to its template form."""
    stripped = path.strip()
    if not stripped.startswith("/"):
        stripped = "/" + stripped
    if "{" in stripped:
        return normalise_path(stripped, allow_placeholders=True)
    return match_path(stripped)[0]


def _resolve(
    path: str, params: dict[str, Any] | None
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Resolve a template or concrete path to (template, path_params, rest_params).

    For a template path, the path-placeholder values come from the caller's
    params (e.g. {"node": "pve1"}); they are removed from the remaining params.
    """
    stripped = path.strip()
    if not stripped.startswith("/"):
        stripped = "/" + stripped
    rest = dict(params or {})
    if "{" in stripped:
        template = normalise_path(stripped, allow_placeholders=True)
        path_params: dict[str, str] = {}
        for seg in template.split("/"):
            match = PLACEHOLDER_RE.match(seg)
            if match:
                name = match.group(1)
                if name not in rest:
                    raise ProxmoxError(
                        f"Missing path parameter {name!r} for {template!r}: pass it in params"
                    )
                path_params[name] = str(rest.pop(name))
        return template, path_params, rest
    template, path_params = match_path(stripped)
    return template, path_params, rest


def _resolve_and_validate(
    path: str, params: dict[str, Any] | None, method: str
) -> tuple[str, str, Any, dict[str, Any]]:
    """Resolve, concretise, re-match and denylist-check a path.

    Returns (template, concrete, endpoint, cleaned_params).

    The path is concretised and re-matched against the schema: the concrete
    path must resolve to exactly the requested template, and the template must
    pass the denylist.
    """
    template, path_params, rest = _resolve(path, params)
    concrete = concretise(template, path_params)
    matched_template, _ = match_path(concrete)
    if matched_template != template:
        raise ProxmoxError(
            f"Path {concrete!r} does not resolve to the requested template {template!r}"
        )
    check_allowed(matched_template, method)
    endpoint = get_endpoint(matched_template, method)
    cleaned = validate_params(endpoint, rest)
    return template, concrete, endpoint, cleaned


def register(mcp: MCPServer) -> None:
    """Register the generic API tools with the MCP server."""

    @mcp.tool(title="Search Proxmox API endpoints", annotations=READ)
    @handle_proxmox_error("see api_describe for the endpoint permission")
    def api_search(query: str, method: str | None = None, limit: int = 30) -> str:
        """Search the Proxmox API schema for endpoints.

        Workflow: api_search, then api_describe, then api_get or api_call.
        Curated tools (get_node_status, guest_power_off, ...) are preferred when they exist.

        Args:
            query: Words to match (case-insensitive, all must match path/description)
            method: Optional HTTP method filter (e.g. "GET")
            limit: Maximum number of results (default: 30)

        Returns a JSON list of {method, path, description}.
        """
        load_schema()  # raises ProxmoxError if the schema cannot be loaded
        words = query.lower().split()
        method_filter = method.upper() if method else None
        results = []
        for endpoint in iter_endpoints():
            if method_filter and endpoint.method != method_filter:
                continue
            if not is_allowed(endpoint.path, endpoint.method):
                continue
            text = f"{endpoint.path} {endpoint.description}".lower()
            if all(word in text for word in words):
                results.append(
                    {
                        "method": endpoint.method,
                        "path": endpoint.path,
                        "description": _first_line(endpoint.description),
                    }
                )
                if len(results) >= limit:
                    break
        return json.dumps(results, indent=2)

    @mcp.tool(title="Describe Proxmox API endpoint", annotations=READ)
    @handle_proxmox_error("see api_describe for the endpoint permission")
    def api_describe(path: str, method: str = "GET") -> str:
        """Describe a Proxmox API endpoint from the schema.

        Workflow: api_search, then api_describe, then api_get or api_call.
        Curated tools (get_node_status, guest_power_off, ...) are preferred when they exist.

        Args:
            path: Template (e.g. "/nodes/{node}/status") or concrete path
            method: HTTP method (default: "GET")

        Returns a JSON object with the path, method, description, permission,
        parameters and returns.
        """
        method = method.upper()
        load_schema()
        template = _resolve_template(path)
        endpoint = get_endpoint(template, method)
        check_allowed(endpoint.path, endpoint.method)
        params = {}
        for name, prop in endpoint.params.items():
            entry: dict[str, Any] = {
                "type": prop.get("type"),
                "optional": bool(prop.get("optional")),
            }
            if "enum" in prop:
                entry["enum"] = prop["enum"]
            if "default" in prop:
                entry["default"] = prop["default"]
            if prop.get("description"):
                entry["description"] = prop["description"]
            params[name] = entry
        return json.dumps(
            {
                "path": endpoint.path,
                "method": endpoint.method,
                "description": endpoint.description,
                "permission": endpoint.permission,
                "parameters": params,
                "returns": endpoint.returns,
            },
            indent=2,
        )

    async def _api_get_impl(path: str, params: dict[str, Any] | None) -> str:
        _, concrete, endpoint, cleaned = await anyio.to_thread.run_sync(
            lambda: _resolve_and_validate(path, params, "GET")
        )

        def _run():
            proxmox = create_proxmox_client()
            try:
                result = proxmox.get(concrete.lstrip("/"), **cleaned)
            except ResourceException as exc:
                raise ProxmoxError(
                    format_permission_error(exc.status_code, exc.content, endpoint.permission)
                ) from exc
            return result

        result = await anyio.to_thread.run_sync(_run)
        return json.dumps(redact(format_response(result)), indent=2)

    @mcp.tool(title="Read Proxmox API endpoint", annotations=READ)
    @handle_proxmox_error("see api_describe for the endpoint permission")
    async def api_get(path: str, params: dict[str, Any] | None = None) -> str:
        """Read a Proxmox API endpoint (GET) through the schema.

        Workflow: api_search, then api_describe, then api_get.
        Curated tools (get_node_status, get_guest_status, ...) are preferred when they exist.

        Args:
            path: Template or concrete path (e.g. "/nodes/{node}/status" or "/nodes/pve1/status")
            params: Non-path parameters; for a template path, path placeholders too

        Returns the redacted response as JSON.
        """
        return await _api_get_impl(path, params)

    @mcp.resource("proxmox://api/{+path}", name="api_get")
    @handle_proxmox_error("see api_describe for the endpoint permission")
    async def api_get_resource(path: str) -> str:
        """Read a Proxmox API endpoint (GET) through the schema."""
        return await _api_get_impl(path, None)

    @mcp.tool(title="Call Proxmox API endpoint", annotations=destructive(idempotent=False))
    @handle_proxmox_error("see api_describe for the endpoint permission")
    async def api_call(
        method: Literal["POST", "PUT", "DELETE"],
        path: str,
        ctx: Context,
        params: dict[str, Any] | None = None,
        confirm_token: str | None = None,
    ) -> str:
        """Call a mutating Proxmox API endpoint (POST/PUT/DELETE), always confirmed.

        Workflow: api_search, then api_describe, then api_call.
        Curated tools (guest_power_off, guest_power_on, ...) are preferred when they exist.

        Args:
            method: HTTP method ("POST", "PUT", or "DELETE")
            path: Template or concrete path
            params: Non-path parameters; for a template path, path placeholders too
            confirm_token: One-time token from a previous CONFIRMATION REQUIRED response

        Returns the redacted result as JSON.
        """
        method_u = method.upper()
        _, concrete, endpoint, cleaned = await anyio.to_thread.run_sync(
            lambda: _resolve_and_validate(path, params, method_u)
        )

        await require_confirmation(
            ctx,
            tool="api_call",
            action=f"{method_u} {concrete}",
            preview={
                "method": method_u,
                "path": concrete,
                "params": redact(cleaned),
                "description": _first_line(endpoint.description),
                "permission": endpoint.permission,
            },
            args={"method": method_u, "path": concrete, "params": cleaned},
            confirm_token=confirm_token,
        )

        def _run():
            proxmox = create_proxmox_client()
            try:
                return getattr(proxmox, method_u.lower())(concrete.lstrip("/"), **cleaned)
            except ResourceException as exc:
                raise ProxmoxError(
                    format_permission_error(exc.status_code, exc.content, endpoint.permission)
                ) from exc

        result = await anyio.to_thread.run_sync(_run)
        return json.dumps(redact(format_response(result)), indent=2)
