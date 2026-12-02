"""The CAD tool policy of a request: ``preferred_tool`` and ``allowed_tools`` (unified CAD modeling, D05).

One setting everywhere (project default, workflow node parameter, AI workspace request snapshot, running switch):
``allowed_tools`` is a hard limit for the race members (heal and diagnosis jobs run on ``ocp`` whatever it says, D2);
``preferred_tool`` (``auto`` or an allowed tool) ranks first among them, never forced. The CAD tool policy is
independent of the AI provider / model choice. A stored policy is the v2 snapshot :meth:`ToolPolicy.frozen` writes
(data made before the native OCP switch is not supported, D8).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cad_engines.protocol import TOOLS

PREFERRED = ("auto", *TOOLS)
SOURCES = ("project", "node", "default")


@dataclass(frozen=True)
class ToolPolicy:
    preferred_tool: str = "auto"
    allowed_tools: tuple[str, ...] = TOOLS
    source: str = "default"

    def __post_init__(self) -> None:
        asked = list(self.allowed_tools)
        if not asked or len(set(asked)) != len(asked) or not set(asked) <= set(TOOLS):
            raise ValueError(f"allowed_tools must be a non-empty subset of {TOOLS} without repeats, not {asked}")
        if self.preferred_tool not in PREFERRED:
            raise ValueError(f"preferred_tool must be one of {PREFERRED}")
        if self.preferred_tool != "auto" and self.preferred_tool not in asked:
            raise ValueError(f"preferred_tool {self.preferred_tool!r} is not among allowed_tools {asked}")
        if self.source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}")
        object.__setattr__(self, "allowed_tools", tuple(t for t in TOOLS if t in asked))  # canonical order

    def frozen(self) -> dict[str, Any]:
        return {"v": 2, "preferred_tool": self.preferred_tool, "allowed_tools": list(self.allowed_tools),
                "source": self.source}

    @classmethod
    def of(cls, data: dict[str, Any] | None, *, source: str | None = None) -> ToolPolicy:
        """The policy of a stored v2 snapshot or setting (None: the default); ``source`` overrides the stored one."""
        data = data or {}
        return cls(preferred_tool=data.get("preferred_tool") or "auto",
                   allowed_tools=tuple(data.get("allowed_tools") or TOOLS),
                   source=source or data.get("source") or "default")


__all__ = ["PREFERRED", "SOURCES", "TOOLS", "ToolPolicy"]
