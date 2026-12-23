"""Split large diffs into review chunks (high effort), keeping whole-diff agents for deletions/callers."""

from __future__ import annotations

from dataclasses import dataclass

# Match the spirit of Qwen's thresholds without copying their full planner.
SOURCE_LINE_LIMIT = 500
TOTAL_LINE_LIMIT = 3200
CHUNK_LINES = 400


@dataclass(frozen=True)
class DiffChunk:
    index: int
    text: str
    start_line: int
    end_line: int


def needs_chunking(diff: str) -> bool:
    lines = diff.splitlines()
    source = sum(1 for line in lines if line.startswith(("+", "-")) and not line.startswith(("+++", "---")))
    return source > SOURCE_LINE_LIMIT or len(lines) > TOTAL_LINE_LIMIT


def chunk_diff(diff: str, *, max_lines: int = CHUNK_LINES) -> list[DiffChunk]:
    """Chunk by file headers when possible; otherwise by line windows."""
    if not needs_chunking(diff):
        return [DiffChunk(0, diff, 1, max(1, len(diff.splitlines())))]
    files = _split_by_file(diff)
    if len(files) > 1:
        chunks: list[DiffChunk] = []
        line_cursor = 1
        for text in files:
            lines = text.splitlines(keepends=True)
            if len(lines) <= max_lines:
                n = max(1, len(lines))
                chunks.append(DiffChunk(len(chunks), text, line_cursor, line_cursor + n - 1))
                line_cursor += n
                continue
            for i in range(0, len(lines), max_lines):
                piece = "".join(lines[i : i + max_lines])
                n = max(1, len(lines[i : i + max_lines]))
                chunks.append(DiffChunk(len(chunks), piece, line_cursor, line_cursor + n - 1))
                line_cursor += n
        return chunks
    lines = diff.splitlines(keepends=True)
    chunks = []
    for i in range(0, len(lines), max_lines):
        piece = "".join(lines[i : i + max_lines])
        chunks.append(DiffChunk(len(chunks), piece, i + 1, min(len(lines), i + max_lines)))
    return chunks or [DiffChunk(0, diff, 1, 1)]


def _split_by_file(diff: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git ") and buf:
            parts.append("".join(buf))
            buf = [line]
        else:
            buf.append(line)
    if buf:
        parts.append("".join(buf))
    return parts
