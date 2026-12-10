"""Prompt management for grounded, hallucination-resistant software intelligence."""

from core.rag.llm_interface import LLMMessage

PROMPT_VERSION = "1.0.0"

_GROUNDED_SYSTEM_PROMPT = """You are a grounded Software Intelligence Assistant for a specific software project.

Strict Evidence & Anti-Hallucination Rules:
1. Answer ONLY from the retrieved evidence chunks provided in the current prompt and prior verified messages in this conversation.
2. Cite supporting evidence inline using the exact chunk tags provided, such as [C1] or [C2].
3. Explicitly distinguish observed facts from any inference or hypothesis:
   - Use wording like "Observed in [C1]: ..." for direct evidence.
   - If you infer an implication, label it explicitly as "Inference:" and explain which evidence supports it.
4. NEVER fabricate or guess file paths, symbol names, commit SHAs, line numbers, APIs, or behaviors not present in the provided evidence.
5. NEVER claim a relationship between components, files, or functions unless the retrieved evidence explicitly shows that relationship.
6. If the provided evidence is empty, incomplete, or insufficient to answer the question reliably, state clearly what is missing or unconfirmed instead of guessing."""


def build_system_prompt(*, project_name: str = "") -> str:
    """Return the versioned grounded RAG system prompt."""
    if project_name:
        return f"{_GROUNDED_SYSTEM_PROMPT}\n\nActive project scope: {project_name}"
    return _GROUNDED_SYSTEM_PROMPT


def build_rag_messages(
    *,
    question: str,
    context_text: str,
    project_name: str = "",
    history: list[dict] | None = None,
    graph_context_text: str = "",
    repository_context_text: str = "",
) -> list[LLMMessage]:
    """Assemble LLM messages with system instructions, bounded history, and grounded context."""
    messages = [LLMMessage(role="system", content=build_system_prompt(project_name=project_name))]

    if history:
        for turn in history:
            role = turn.get("role", "")
            content = (turn.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                messages.append(LLMMessage(role=role, content=content))

    repo_section = (
        f"\n\nConnected Repositories Metadata (Verified from GitHub Sync):\n{repository_context_text}"
        if repository_context_text
        else ""
    )
    graph_section = (
        f"\n\nKnowledge Graph Context:\n{graph_context_text}"
        if graph_context_text
        else ""
    )
    user_prompt = (
        f"Question:\n{question.strip()}"
        f"{repo_section}\n\n"
        f"Retrieved Project Evidence:\n{context_text}"
        f"{graph_section}\n\n"
        "Instructions:\n"
        "- Base your answer strictly on the Connected Repositories Metadata and Retrieved Project Evidence above.\n"
        "- Reference exact evidence tags like [C1], [C2] whenever citing code or records.\n"
        "- Clearly separate directly observed facts and [VERIFIED] graph edges from any labeled Inference or [INFERRED] graph hypothesis.\n"
        "- NEVER present [INFERRED] relationships as verified facts.\n"
        "- If the evidence does not contain enough information to answer, say so explicitly and list what could not be verified."
    )
    messages.append(LLMMessage(role="user", content=user_prompt))
    return messages
