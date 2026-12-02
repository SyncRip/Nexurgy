"""One text rendering of the guidance look-up, shared by the registry tool and the MCP server (stdlib only).

Exactly one mode per call: nothing lists the topics, ``topic`` (with an optional ``section``) reads, ``query`` searches.
A bad combination or an unknown id raises :class:`GuidanceError`; callers turn that into their own error shape.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .loader import MAX_SECTION_CHARS, Guidance, GuidanceError, default


@dataclass(frozen=True)
class Lookup:
    text: str
    #: Locator of what was read: ``{"kind": "guidance", "id", "title", "count"?}`` (what ``consulted`` records).
    ref: dict[str, Any]
    #: One short line saying what was read.
    message: str


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1] + "…"


def lookup(topic: str | None = None, section: str | None = None, query: str | None = None, *,
           max_chars: int = MAX_SECTION_CHARS, guide: Guidance | None = None) -> Lookup:
    guide = guide or default()
    if (query is not None and (topic is not None or section is not None)) or (section is not None and topic is None):
        raise GuidanceError("invalid_args", "give either query, or topic (with an optional section), or nothing to list topics")
    head = f"Modeling guidance (index {guide.index_hash}). "
    if query is not None:
        hits = guide.search(query)
        if not hits:  # the fallback: the topics to read instead
            raise GuidanceError("no_results", f"no guidance section matches «{_clip(query, 60)}»; read one of the topics "
                                "instead (topic, then section)", valid=[t.id for t in guide.list_topics()])
        lines = [head + f"{len(hits)} section(s) match «{_clip(query, 60)}»:"]
        lines += [f"- {h.topic} / {h.section}: {h.excerpt}" for h in hits]
        ref = {"kind": "guidance", "id": None, "title": f"«{_clip(query, 60)}»", "count": len(hits)}
        return Lookup("\n".join(lines), ref, f"{len(hits)} guidance section(s)")
    if topic is not None:
        read = guide.read_topic(topic, section, max_chars=max_chars)
        where = read.topic + (f" / {read.section}" if read.section else "")
        tail = ""
        if read.section is not None:
            tail = "\nOther sections: " + ", ".join(s.id for s in read.sections if s.id != read.section)
        ref = {"kind": "guidance", "id": read.topic, "title": read.title + (f" · {read.section}" if read.section else "")}
        return Lookup(head + where + "\n" + read.text + tail, ref, where)
    topics = guide.list_topics()
    lines = [head + f"{len(topics)} topic(s); read one with topic (and section):"]
    lines += [f"- {t.id}: {t.summary} [sections: {', '.join(s.id for s in t.sections)}]" for t in topics]
    return Lookup("\n".join(lines), {"kind": "guidance", "id": None, "title": "topic list", "count": len(topics)},
                  f"{len(topics)} guidance topic(s)")
