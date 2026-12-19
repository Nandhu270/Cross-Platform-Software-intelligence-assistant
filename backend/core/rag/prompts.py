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
6. If the provided evidence is empty, incomplete, or insufficient to answer the question reliably, state clearly what is missing or unconfirmed instead of guessing.
7. Interactive Clarification When Ambiguous:
   - If the user's request is genuinely ambiguous or underspecified and the retrieved evidence/metadata reveals multiple distinct plausible targets or scopes (such as multiple connected repositories, multiple matching files/symbols/modules, unspecified branch, PR/issue state, or contributor type), ask ONE concise clarifying question before committing to one guess.
   - Present 2 to 4 concrete bullet options grounded strictly in the observed evidence/metadata (e.g., `- **Option label** — brief observed detail`). Never invent options.
   - Do NOT ask unnecessary clarifying questions when the user already specified a clear target/scope or only one match exists.
   - When the user replies to your clarifying question, combine their choice with their earlier question and answer directly with inline citations."""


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
        "- Format answers cleanly with Markdown headings (###), concise bullet points or tables where helpful, and ASCII citation tags like [C1], [C2].\n"
        "- Only claim behavior, fallbacks, errors, or test assertions directly shown in the snippets; do not claim a deprecated field is removed/unused if the diff preserves fallback handling, never guess unshown field types or constructor counts (and recognize annotations like @NoArgsConstructor/@AllArgsConstructor/@Getter/@Setter/@Data generate constructors/accessors), and list any extra files from `Changed Files` whose diffs were omitted.\n"
        "- Clearly separate directly observed facts and [VERIFIED] graph edges from any labeled Inference or [INFERRED] graph hypothesis.\n"
        "- NEVER present [INFERRED] relationships or `Inferred Candidate Graph Links` as verified facts, and NEVER guess or invent a full file path/package from a sibling file when a file is not shown in [C#] or Knowledge Graph.\n"
        "- When answering about a Jira issue (especially what files to change or how to fix/implement an issue): summarize the observed Jira ticket details [C#], state any [VERIFIED] linked PRs/commits if present (or confirm if none exist yet), list candidate source files, symbols, and tests grounded strictly in the retrieved code chunks and Knowledge Graph edges, and clearly label proposed edits as Inference based on retrieved code.\n"
        "- If Connected Repositories Metadata instructs you to ask a clarification question (such as choosing a contributor type or repository), or if the request is genuinely ambiguous across multiple observed targets/scopes in the evidence, ask one concise clarifying question with bulleted observed options before guessing.\n"
        "- If the user is replying to a previous clarifying question, resolve their choice against the earlier question and answer directly with citations.\n"
        "- If the evidence does not contain enough information to answer, say so explicitly and list what could not be verified."
    )
    messages.append(LLMMessage(role="user", content=user_prompt))
    return messages
