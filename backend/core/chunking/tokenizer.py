"""Deterministic code-aware token counter without external network dependencies."""

import re

# Splits camelCase/snake_case sub-words, numbers, operators/punctuation, and newlines.
_TOKEN_PATTERN = re.compile(
    r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\b)|[0-9]+|[^\s\w]|\n"
)


class TokenCounter:
    """Measures text length in tokens rather than fixed character counts."""

    def count_tokens(self, text: str) -> int:
        """Return token count for a string."""
        if not text:
            return 0
        return len(_TOKEN_PATTERN.findall(text))

    def count_lines(self, lines: list[str]) -> int:
        """Return token count across joined source lines."""
        if not lines:
            return 0
        return self.count_tokens("\n".join(lines))
