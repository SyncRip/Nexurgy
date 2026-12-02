"""Read-only index over the static modeling guidance in ``content/`` (stdlib only, deterministic).

One markdown file per topic: a ``---`` frontmatter block (``id``, ``title``, ``summary``, ``applies_to``, ``source``,
optional ``keywords``: more search words, e.g. the Chinese terms of the topic), then sections split on ``## `` headings
(text before the first one is the section ``overview``). Topic and section ids are looked up in the in-memory index; a
caller-supplied string is never joined into a path. ``index_hash`` identifies the exact content a reader saw. Search
is keyword scoring with a stable order (no vectors), over the tokens of :func:`tokens` (ASCII words, CJK characters
and character pairs).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CONTENT_DIR = Path(__file__).resolve().parent / "content"
#: One section read must fit a look-up result (``services.assistant_tools.RESULT_CHARS_MAX``).
MAX_SECTION_CHARS = 6_000
FRONT_KEYS = ("id", "title", "summary", "applies_to", "source")
OPTIONAL_KEYS = ("keywords",)
APPLIES_TO = ("ops", "assembly", "all")
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
#: A lowercase ASCII word, or a run of CJK characters (ideographs, kana, hangul).
_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]+")


def tokens(text: str) -> list[str]:
    """The search tokens of ``text``, for the index and the query alike (in order, each once): lowercase ASCII words
    ``[a-z0-9_]+``, and for a CJK run (which has no spaces between words) each character and each adjacent pair, so
    "开放曲面" also finds "曲面" and "放样" finds "放样". Anything else separates tokens."""
    out: list[str] = []
    for run in _TOKEN_RE.findall(text.lower()):
        out += [run] if run.isascii() else [*run, *(run[i:i + 2] for i in range(len(run) - 1))]
    return list(dict.fromkeys(out))


class GuidanceError(Exception):
    """A bad request or a malformed content file; ``code`` is a stable snake_case identifier."""

    def __init__(self, code: str, message: str, *, valid: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.valid = valid or []


@dataclass(frozen=True)
class SectionInfo:
    id: str
    title: str
    chars: int


@dataclass(frozen=True)
class TopicInfo:
    id: str
    title: str
    summary: str
    applies_to: str
    source: str
    sections: tuple[SectionInfo, ...]


@dataclass(frozen=True)
class ReadResult:
    topic: str
    section: str | None
    title: str
    text: str
    #: True when ``text`` is not the whole thing asked for (cut at ``max_chars``, or an outline instead of a long topic).
    truncated: bool
    sections: tuple[SectionInfo, ...]
    index_hash: str


@dataclass(frozen=True)
class Hit:
    topic: str
    section: str
    title: str
    score: int
    excerpt: str


@dataclass(frozen=True)
class _Section:
    id: str
    title: str
    text: str


@dataclass(frozen=True)
class _Topic:
    info: TopicInfo
    sections: tuple[_Section, ...]
    keywords: str = ""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _parse(path: Path) -> _Topic:
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        raise GuidanceError("bad_content", f"{path.name}: the file must start with a --- frontmatter block")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise GuidanceError("bad_content", f"{path.name}: the frontmatter block is not closed") from None
    front: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or key not in FRONT_KEYS + OPTIONAL_KEYS or key in front or not value:
            raise GuidanceError("bad_content", f"{path.name}: invalid frontmatter line {line!r}")
        front[key] = value
    missing = [k for k in FRONT_KEYS if k not in front]
    if missing:
        raise GuidanceError("bad_content", f"{path.name}: frontmatter lacks {', '.join(missing)}")
    if front["id"] != path.stem or not _ID_RE.match(front["id"]):
        raise GuidanceError("bad_content", f"{path.name}: id must be the kebab-case file name, got {front['id']!r}")
    if front["applies_to"] not in APPLIES_TO:
        raise GuidanceError("bad_content", f"{path.name}: applies_to must be one of {', '.join(APPLIES_TO)}")

    sections: list[_Section] = []
    title, buf = "Overview", []
    started = False  # the text before the first "## " heading is the overview (an optional "# " title line is dropped)

    def flush() -> None:
        text = "\n".join(buf).strip()
        if text or started:
            sections.append(_Section(_slug(title), title, text))

    for line in lines[end + 1:]:
        if line.startswith("## "):
            flush()
            title, buf, started = line[3:].strip(), [], True
        elif line.startswith("# ") and not started and not buf:
            continue
        else:
            buf.append(line)
    flush()
    seen: set[str] = set()
    for s in sections:
        if not s.id or s.id in seen:
            raise GuidanceError("bad_content", f"{path.name}: empty or duplicate section id for {s.title!r}")
        seen.add(s.id)
    info = TopicInfo(front["id"], front["title"], front["summary"], front["applies_to"], front["source"],
                     tuple(SectionInfo(s.id, s.title, len(s.text)) for s in sections))
    return _Topic(info, tuple(sections), front.get("keywords", ""))


def _cut(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    nl = head.rfind("\n")
    return (head[:nl] if nl > limit // 2 else head).rstrip() + "\n[cut]", True


class Guidance:
    """The index of one content directory."""

    def __init__(self, directory: Path | None = None) -> None:
        directory = directory or CONTENT_DIR
        topics = [_parse(p) for p in sorted(directory.glob("*.md"))]
        self._topics = {t.info.id: t for t in topics}
        digest = hashlib.sha256()
        for p in sorted(directory.glob("*.md")):
            digest.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
        self.index_hash = digest.hexdigest()[:16]

    def list_topics(self) -> list[TopicInfo]:
        return [t.info for t in self._topics.values()]

    def _topic(self, topic_id: str) -> _Topic:
        topic = self._topics.get(topic_id)
        if topic is None:
            raise GuidanceError("unknown_topic", f"no guidance topic {topic_id!r}", valid=list(self._topics))
        return topic

    def read_topic(self, topic_id: str, section: str | None = None, max_chars: int = MAX_SECTION_CHARS) -> ReadResult:
        """A section, or the whole topic when it fits ``max_chars`` (else its outline, ``truncated`` true)."""
        topic = self._topic(topic_id)
        info = topic.info
        if section is not None:
            found = next((s for s in topic.sections if s.id == section), None)
            if found is None:
                raise GuidanceError("unknown_section", f"topic {topic_id!r} has no section {section!r}",
                                    valid=[s.id for s in topic.sections])
            text, cut = _cut(f"## {found.title}\n{found.text}", max_chars)
            return ReadResult(info.id, found.id, found.title, text, cut, info.sections, self.index_hash)
        whole = "\n\n".join(f"## {s.title}\n{s.text}" if s.id != "overview" else s.text for s in topic.sections).strip()
        if len(whole) <= max_chars:
            return ReadResult(info.id, None, info.title, whole, False, info.sections, self.index_hash)
        outline = "\n".join(f"- {s.id}: {s.title} ({s.chars} chars)" for s in info.sections)
        # The outline is bounded by the section count, so it is returned whole whatever ``max_chars`` is.
        text = f"{info.title}: {info.summary}\nRead one section at a time:\n{outline}"
        return ReadResult(info.id, None, info.title, text, True, info.sections, self.index_hash)

    def search(self, query: str, limit: int = 5) -> list[Hit]:
        """Sections ranked by token occurrences (:func:`tokens` of the query; topic title, summary and keywords x2,
        section title x3, body x1), then by topic id and section order, so equal scores always come back in the same
        order. An occurrence is counted in the lowercased text: for a CJK token that is exactly its count among the
        text's own tokens, and for an ASCII word it is the substring count search always used (English results stay
        as they were). A CJK pair is a word, a single CJK character only a fallback (it occurs in many unrelated words):
        the weighted occurrences of the query's pairs rank first, ``score`` (every token) within them, so "开放曲面"
        ranks a section that says 曲面 above one that only shares 放. A blank query raises ``empty_query``; any other
        query without a hit returns []."""
        if not query.strip():
            raise GuidanceError("empty_query", "the query is empty")
        words = tokens(query)
        pairs = [w for w in words if len(w) == 2 and not w.isascii()]
        ranked: list[tuple[int, int, int, Hit]] = []
        for tid, topic in self._topics.items():
            meta = f"{topic.info.title} {topic.info.summary} {topic.keywords}".lower()
            for order, s in enumerate(topic.sections):
                body, title = s.text.lower(), s.title.lower()
                counts = {w: 2 * meta.count(w) + 3 * title.count(w) + body.count(w) for w in words}
                score = sum(counts.values())
                if score:
                    ranked.append((sum(counts[w] for w in pairs), score, order, Hit(tid, s.id, s.title, score, _excerpt(s.text, words))))
        ranked.sort(key=lambda r: (-r[0], -r[1], r[3].topic, r[2]))
        return [h for *_, h in ranked[:max(1, limit)]]


def _excerpt(text: str, words: list[str], width: int = 160) -> str:
    low = text.lower()
    at = min((i for i in (low.find(w) for w in words) if i >= 0), default=0)
    start = max(0, at - width // 4)
    return " ".join(text[start:start + width].split())


@lru_cache(maxsize=1)
def default() -> Guidance:
    return Guidance()
