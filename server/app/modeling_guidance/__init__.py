"""Static modeling guidance for agents: a read-only index over adapted markdown (see ``content/NOTICE``).

Pure library: standard library only, so a standalone process can import it without the agent stack, the database or
the CAD kernel. The registry tool (``services.assistant_queries``) and the MCP server (``mcp_server``) both call it.
"""

from __future__ import annotations

from .loader import (
    CONTENT_DIR,
    MAX_SECTION_CHARS,
    Guidance,
    GuidanceError,
    Hit,
    ReadResult,
    SectionInfo,
    TopicInfo,
    default,
)
from .render import Lookup, lookup

__all__ = ["CONTENT_DIR", "MAX_SECTION_CHARS", "Guidance", "GuidanceError", "Hit", "ReadResult", "SectionInfo",
           "TopicInfo", "Lookup", "default", "lookup", "list_topics", "read_topic", "search", "index_hash"]


def list_topics() -> list[TopicInfo]:
    return default().list_topics()


def read_topic(topic_id: str, section: str | None = None, max_chars: int = MAX_SECTION_CHARS) -> ReadResult:
    return default().read_topic(topic_id, section, max_chars)


def search(query: str, limit: int = 5) -> list[Hit]:
    return default().search(query, limit)


def index_hash() -> str:
    return default().index_hash
