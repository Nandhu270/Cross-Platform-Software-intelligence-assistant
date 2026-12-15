"""Pure helpers for interactive clarification detection, suggestion extraction, and follow-up resolution."""

import re

_CLARIFY_CUE_RE = re.compile(
    r"\b(which|specify|would you like|do you mean|could you clarify|please clarify|"
    r"choose|select|prefer|confirm|let me know|are you asking about|which one)\b",
    re.IGNORECASE,
)

_NEW_STANDALONE_QUESTION_RE = re.compile(
    r"^(what|how|why|where|when|who|summarize|explain|list|show|compare|find|tell me|give me)\b",
    re.IGNORECASE,
)

_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$")
_LEADING_EMPHASIS_RE = re.compile(r"^(?:\*\*([^*]{1,60})\*\*|`([^`]{1,60})`)")
_POSITIONAL_REPLY_RE = re.compile(
    r"^(?:option\s*)?(?:\d+|first|second|third|fourth|last|both|all|neither)(?:\s+one)?$",
    re.IGNORECASE,
)
_BARE_NUMBER_RE = re.compile(r"^#?(\d{1,7})$")


def is_clarification_prompt(text: str) -> bool:
    """Return True when an assistant message appears to ask a clarifying question."""
    cleaned = (text or "").strip()
    if not cleaned or "?" not in cleaned:
        return False
    return bool(_CLARIFY_CUE_RE.search(cleaned))


def _clean_option_label(raw_item: str) -> str:
    text = (raw_item or "").strip()
    if not text:
        return ""
    # Strip trailing citation tags like [C1] or 【C1】
    text = re.sub(r"\s*[\[【]C\d+[\]】]\s*$", "", text).strip()

    m = _LEADING_EMPHASIS_RE.match(text)
    if m:
        candidate = (m.group(1) or m.group(2) or "").strip()
    else:
        # Take concise label before explanatory separator
        candidate = re.split(r"\s*(?::|—|–|\s-\s|\()\s*", text, maxsplit=1)[0].strip()
        candidate = candidate.strip("`*_\"' ")

    if not candidate or len(candidate) > 60:
        return ""
    return candidate


def extract_suggested_replies(text: str, *, max_options: int = 5) -> list[str]:
    """Extract 2-5 concise clickable reply labels from an assistant clarification message."""
    cleaned = (text or "").strip()
    if not cleaned or len(cleaned) > 1500 or "```" in cleaned:
        return []
    if not is_clarification_prompt(cleaned):
        return []

    options: list[str] = []
    seen_lower: set[str] = set()
    for line in cleaned.splitlines():
        m = _BULLET_LINE_RE.match(line)
        if not m:
            continue
        label = _clean_option_label(m.group(1))
        if not label:
            continue
        low = label.lower()
        if low in seen_lower:
            continue
        seen_lower.add(low)
        options.append(label)
        if len(options) > max_options:
            return []

    if len(options) < 2:
        return []
    return options


def is_clarification_followup(
    question: str,
    history_turns: list[dict],
) -> tuple[bool, str, str]:
    """Detect whether the current user message answers a prior assistant clarification question.

    Returns `(is_followup, previous_user_question, last_assistant_message)`.
    """
    cleaned = (question or "").strip()
    if not cleaned or not history_turns:
        return False, "", ""

    last_assistant_idx = None
    for idx in range(len(history_turns) - 1, -1, -1):
        if history_turns[idx].get("role") == "assistant":
            last_assistant_idx = idx
            break
    if last_assistant_idx is None:
        return False, "", ""

    last_assistant = (history_turns[last_assistant_idx].get("content") or "").strip()
    if not is_clarification_prompt(last_assistant):
        return False, "", ""

    prev_user = ""
    for idx in range(last_assistant_idx - 1, -1, -1):
        if history_turns[idx].get("role") == "user":
            prev_user = (history_turns[idx].get("content") or "").strip()
            break
    if not prev_user:
        return False, "", ""

    words = cleaned.split()
    is_new_standalone = (
        bool(_NEW_STANDALONE_QUESTION_RE.match(cleaned))
        and len(words) >= 5
    )
    if is_new_standalone or len(words) > 12:
        return False, "", ""

    return True, prev_user, last_assistant


def build_followup_retrieval_query(
    question: str,
    prev_user_question: str,
    last_assistant_msg: str,
) -> str:
    """Enrich short clarification replies with prior question & option context for retrieval."""
    cleaned = (question or "").strip()
    parts: list[str] = []
    if prev_user_question:
        parts.append(prev_user_question.strip())

    # Positional/numeric option replies (e.g. '2', 'option 1', 'second', 'both')
    if _POSITIONAL_REPLY_RE.match(cleaned) and not cleaned.startswith("#"):
        options = extract_suggested_replies(last_assistant_msg)
        num_match = _BARE_NUMBER_RE.match(cleaned)
        if options:
            if num_match and 1 <= int(num_match.group(1)) <= len(options):
                parts.append(options[int(num_match.group(1)) - 1])
            else:
                parts.append(" ".join(options))
        parts.append(cleaned)
    else:
        num_match = _BARE_NUMBER_RE.match(cleaned)
        if num_match:
            num = num_match.group(1)
            combined_ctx = f"{prev_user_question} {last_assistant_msg}".lower()
            if "pull request" in combined_ctx or "pr #" in combined_ctx or "pr " in combined_ctx:
                parts.append(f"PR #{num}")
            elif "issue" in combined_ctx:
                parts.append(f"Issue #{num}")
            else:
                parts.append(cleaned)
        else:
            parts.append(cleaned)

    joined = " ".join(p for p in parts if p).strip()
    return joined[:400]
