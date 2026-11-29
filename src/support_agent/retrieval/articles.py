"""Load help-center markdown articles and split them into heading-scoped chunks."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from support_agent.contracts.retrieval import Article, Chunk

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", re.S)
# Sections shorter than this merge into the next one (ADR 0020).
DEFAULT_MIN_CHARS = 300
_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.M)


def parse_article(text: str) -> Article:
    match = _FRONT_MATTER.match(text)
    if not match:
        raise ValueError("article is missing YAML front matter")
    meta = yaml.safe_load(match.group(1))
    return Article(
        id=meta["id"],
        slug=meta["slug"],
        title=meta["title"],
        category=meta["category"],
        updated_at=meta["updated_at"],
        body=match.group(2).strip(),
    )


def load_articles(directory: Path) -> list[Article]:
    articles = [
        parse_article(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.md"))
    ]
    ids = [a.id for a in articles]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate article ids in help center")
    return articles


def chunk_article(
    article: Article, *, max_chars: int = 1200, min_chars: int = DEFAULT_MIN_CHARS
) -> list[Chunk]:
    """One chunk per `## ` section (the intro before the first heading is its own chunk).
    Sections longer than `max_chars` are split on paragraph boundaries. With `min_chars`,
    a section shorter than that is merged into the next one (headings kept inline) while the
    merged text stays within `max_chars`, so tiny sections stop being their own chunks."""
    sections: list[tuple[str | None, str]] = []
    positions = list(_HEADING.finditer(article.body))
    intro = article.body[: positions[0].start()] if positions else article.body
    if intro.strip():
        sections.append((None, intro.strip()))
    for i, m in enumerate(positions):
        end = positions[i + 1].start() if i + 1 < len(positions) else len(article.body)
        sections.append((m.group(1).strip(), article.body[m.end() : end].strip()))

    chunks: list[Chunk] = []
    for heading, text in _merge_small(sections, min_chars, max_chars):
        for part in _split_paragraphs(text, max_chars):
            chunks.append(
                Chunk(
                    id=f"{article.id}#{len(chunks)}",
                    article_id=article.id,
                    index=len(chunks),
                    heading=heading,
                    text=part,
                )
            )
    return chunks


def _merge_small(
    sections: list[tuple[str | None, str]], min_chars: int, max_chars: int
) -> list[tuple[str | None, str]]:
    if min_chars <= 0:
        return sections
    merged: list[tuple[str | None, str]] = []
    for heading, text in sections:
        if merged and len(merged[-1][1]) < min_chars:
            prev_heading, prev_text = merged[-1]
            block = f"## {heading}\n{text}" if heading else text
            joined = f"{prev_text}\n\n{block}"
            if len(joined) <= max_chars:
                merged[-1] = (prev_heading, joined)
                continue
        merged.append((heading, text))
    return merged


def _split_paragraphs(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text] if text else []
    parts: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", text):
        if current and len(current) + len(para) + 2 > max_chars:
            parts.append(current.strip())
            current = ""
        current += para + "\n\n"
    if current.strip():
        parts.append(current.strip())
    return parts
