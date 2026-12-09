"""Line-boundary and structural-block splitting helpers shared across chunkers."""

import re

from core.chunking.config import ChunkingConfig
from core.chunking.tokenizer import TokenCounter

_CONTROL_BOUNDARY_RE = re.compile(
    r"^\s*(?:if|elif|else|for|while|try|except|finally|with|switch|case|catch|def|async\s+def|function|class|return)\b"
)


def split_lines_into_structural_blocks(
    lines: list[str], base_start_line: int
) -> list[tuple[int, int, list[str]]]:
    """Group lines into structural blocks separated by blank lines or control boundaries."""
    blocks: list[tuple[int, int, list[str]]] = []
    current: list[str] = []
    block_start = base_start_line

    for offset, line in enumerate(lines):
        abs_line = base_start_line + offset
        is_blank = line.strip() == ""
        is_boundary = bool(_CONTROL_BOUNDARY_RE.match(line)) and len(current) >= 4

        if is_blank:
            if current:
                blocks.append((block_start, abs_line - 1, current))
                current = []
            block_start = abs_line + 1
            continue

        if is_boundary and current:
            blocks.append((block_start, abs_line - 1, current))
            current = [line]
            block_start = abs_line
            continue

        if not current:
            block_start = abs_line
        current.append(line)

    if current:
        blocks.append((block_start, base_start_line + len(lines) - 1, current))

    return blocks


def split_single_block_by_token_window(
    *,
    lines: list[str],
    start_line: int,
    config: ChunkingConfig,
    token_counter: TokenCounter,
) -> list[tuple[int, int, str]]:
    """Split an oversized block on line boundaries while enforcing both token and char caps."""
    windows: list[tuple[int, int, str]] = []
    idx = 0
    total = len(lines)

    while idx < total:
        # Handle pathological single huge lines (e.g. minified JS or base64 literals)
        if len(lines[idx]) > config.max_chars:
            raw_line = lines[idx]
            line_num = start_line + idx
            for offset in range(0, len(raw_line), config.max_chars):
                seg = raw_line[offset : offset + config.max_chars]
                if seg.strip():
                    windows.append((line_num, line_num, seg))
            idx += 1
            continue

        end_idx = idx
        running_tokens = 0
        running_chars = 0
        while end_idx < total:
            line = lines[end_idx]
            line_tokens = max(1, token_counter.count_tokens(line))
            line_chars = len(line) + (1 if end_idx > idx else 0)
            if end_idx > idx and (
                running_tokens + line_tokens > config.target_tokens
                or running_chars + line_chars > config.max_chars
            ):
                break
            if running_chars + line_chars > config.max_chars:
                break
            running_tokens += line_tokens
            running_chars += line_chars
            end_idx += 1
            if running_tokens >= config.max_tokens:
                break

        slice_lines = lines[idx:end_idx]
        text = "\n".join(slice_lines)
        if text.strip():
            windows.append((start_line + idx, start_line + end_idx - 1, text))

        if end_idx >= total:
            break

        # Step backward from end_idx to preserve up to overlap_tokens without blowing char cap.
        overlap = 0
        overlap_chars = 0
        back_idx = end_idx
        while (
            back_idx > idx + 1
            and overlap < config.overlap_tokens
            and overlap_chars < config.max_chars // 4
        ):
            back_idx -= 1
            overlap += max(1, token_counter.count_tokens(lines[back_idx]))
            overlap_chars += len(lines[back_idx]) + 1
        idx = back_idx if back_idx > idx else end_idx

    return windows


def pack_structural_blocks(
    *,
    blocks: list[tuple[int, int, list[str]]],
    config: ChunkingConfig,
    token_counter: TokenCounter,
) -> list[tuple[int, int, str]]:
    """Pack structural blocks into target-sized chunks, splitting oversized blocks."""
    segments: list[tuple[int, int, str]] = []
    acc_lines: list[str] = []
    acc_start: int | None = None
    acc_end: int | None = None
    acc_tokens = 0
    acc_chars = 0

    def _flush():
        nonlocal acc_lines, acc_start, acc_end, acc_tokens, acc_chars
        if acc_lines and acc_start is not None and acc_end is not None:
            text = "\n".join(acc_lines)
            if text.strip():
                segments.append((acc_start, acc_end, text))
        acc_lines = []
        acc_start = None
        acc_end = None
        acc_tokens = 0
        acc_chars = 0

    for b_start, b_end, b_lines in blocks:
        b_text = "\n".join(b_lines)
        b_tokens = token_counter.count_tokens(b_text)
        b_chars = len(b_text)

        if b_tokens > config.max_tokens or b_chars > config.max_chars:
            _flush()
            segments.extend(
                split_single_block_by_token_window(
                    lines=b_lines,
                    start_line=b_start,
                    config=config,
                    token_counter=token_counter,
                )
            )
            continue

        if acc_lines and (
            acc_tokens + b_tokens > config.target_tokens
            or acc_chars + b_chars + 1 > config.max_chars
        ):
            _flush()

        if acc_start is None:
            acc_start = b_start
        acc_end = b_end
        acc_lines.extend(b_lines)
        acc_tokens += b_tokens
        acc_chars += b_chars + 1

    _flush()
    return segments
