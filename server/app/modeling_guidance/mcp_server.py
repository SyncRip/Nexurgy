"""Standalone, read-only MCP server over the modeling guidance (stdio). Not part of the API server or the worker.

Run from ``server/`` (the ``mcp`` package lives in the optional ``guidance-mcp`` dependency group)::

    uv run --frozen --group guidance-mcp python -m app.modeling_guidance.mcp_server

It serves the static files in ``content/`` only: no database, no tokens, no network, no writes. ``mcp`` is imported inside
:func:`build_server`, so importing this module (and the package) works without it.
"""

from __future__ import annotations

from . import GuidanceError, lookup

SERVER_NAME = "partroute-modeling-guidance"
INSTRUCTIONS = (
    "Nexurgy's CAD modeling guidance: how to order features, repair kernel build errors by error code, set datums, "
    "validate and report, and read requirements. It is static reference material about how to model, not facts about any "
    "project. Call list_guidance first, then read_guidance with a topic (and a section), or search_guidance."
)


def _message(exc: GuidanceError) -> str:
    valid = f" Valid ids: {', '.join(exc.valid)}." if exc.valid else ""
    return f"{exc.code}: {exc.message}.{valid}"


def build_server():
    """The MCPServer with its three read-only tools (imports ``mcp`` here, not at module level)."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    def _text(topic: str | None = None, section: str | None = None, query: str | None = None) -> str:
        try:
            return lookup(topic, section, query).text
        except GuidanceError as exc:
            raise ToolError(_message(exc)) from None  # a ToolError's text reaches the caller; other exceptions' does not

    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    @server.tool(name="list_guidance", annotations=read_only,
                 description="List the guidance topics with a one-line summary and their section ids.")
    def list_guidance() -> str:
        return _text()

    @server.tool(name="read_guidance", annotations=read_only,
                 description="Read one guidance topic, or one section of it. A long topic returns its outline; read a section.")
    def read_guidance(topic: str, section: str | None = None) -> str:
        return _text(topic=topic, section=section)

    @server.tool(name="search_guidance", annotations=read_only,
                 description="Search all guidance by keywords (for example an error code such as shell_failed); returns matching sections.")
    def search_guidance(query: str) -> str:
        return _text(query=query)

    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
