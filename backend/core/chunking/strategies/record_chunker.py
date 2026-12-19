"""Record-aware chunking strategy for Jira issues, Pull Requests, and Git commits."""

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import CanonicalChunk, CanonicalDocument
from core.chunking.strategies.base_helpers import build_canonical_chunk
from core.chunking.strategies.splitting import split_single_block_by_token_window
from core.chunking.tokenizer import TokenCounter


class SoftwareRecordChunker(BaseChunkingStrategy):
    """Chunk Jira issues, Pull Requests, and Commits while preserving provenance and ACLs."""

    name = "software_record_chunker"
    supported_document_types = ("jira_issue", "github_issue", "pull_request", "commit")

    def supports(self, document: CanonicalDocument) -> bool:
        if document.document_type not in self.supported_document_types:
            return False
        pr = document.parse_result
        return pr is not None and pr.status in {"parsed", "partial"}

    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        if document.document_type in {"jira_issue", "github_issue"}:
            return self._chunk_jira(document, config=config, token_counter=token_counter)
        if document.document_type == "pull_request":
            return self._chunk_pr(document, config=config, token_counter=token_counter)
        return self._chunk_commit(document, config=config, token_counter=token_counter)

    def _chunk_jira(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        issue_key = str(meta.get("issue_key") or meta.get("issue_id") or document.document_id)
        issue_id = str(meta.get("issue_id") or issue_key)
        summary = str(meta.get("summary") or meta.get("title") or issue_key)
        total_lines = max(1, len(document.content.splitlines()))

        is_github = document.document_type == "github_issue"
        label = "GitHub Issue" if is_github else "Jira Issue"
        overview_lines = [
            f"{label}: {issue_key} — {summary}",
            f"Type: {meta.get('issue_type', '')} | Status: {meta.get('issue_status', '')} | Priority: {meta.get('priority', '')}",
        ]
        if meta.get("labels"):
            overview_lines.append(f"Labels: {', '.join(meta['labels'])}")
        if meta.get("components"):
            overview_lines.append(f"Components: {', '.join(meta['components'])}")
        if meta.get("fix_versions"):
            overview_lines.append(f"Fix Versions: {', '.join(meta['fix_versions'])}")
        if meta.get("parent_key"):
            overview_lines.append(f"Parent Issue: {meta['parent_key']}")
        if meta.get("issue_links"):
            overview_lines.append(f"Linked Issues: {'; '.join(meta['issue_links'][:10])}")
        if meta.get("assignee") or meta.get("reporter"):
            overview_lines.append(
                f"Assignee: {meta.get('assignee') or 'Unassigned'} | Reporter: {meta.get('reporter') or 'Unknown'}"
            )
        if meta.get("source_url"):
            overview_lines.append(f"URL: {meta['source_url']}")
        if meta.get("updated_at") or meta.get("created_at"):
            overview_lines.append(
                f"Timestamps: created={meta.get('created_at', '')}, updated={meta.get('updated_at', '')}"
            )
        if meta.get("description"):
            overview_lines.append(f"\nDescription:\n{meta['description']}")

        overview_text = "\n".join(overview_lines).strip()
        common_meta = {
            "source_type": document.document_type,
            "issue_id": issue_id,
            "issue_key": issue_key,
            "issue_status": meta.get("issue_status", ""),
            "priority": meta.get("priority", ""),
            "labels": meta.get("labels") or [],
            "components": meta.get("components") or [],
            "headings": [f"{issue_key}: {summary}"],
            "created_at": meta.get("created_at", ""),
            "updated_at": meta.get("updated_at", ""),
            "timestamp": meta.get("updated_at") or meta.get("created_at") or "",
            "permissions": meta.get("permissions") or {},
        }

        chunks: list[CanonicalChunk] = []
        parent_chunk = build_canonical_chunk(
            document=document,
            config=config,
            token_counter=token_counter,
            content=overview_text
            if token_counter.count_tokens(overview_text) <= config.max_tokens
            else "\n".join(overview_text.splitlines()[:10]),
            symbol_key=f"jira:{issue_key}:overview",
            start_line=1,
            end_line=total_lines,
            chunker_name=self.name,
            metadata={
                **common_meta,
                "chunk_role": "jira_issue_overview",
                "symbol_name": issue_key,
                "qualified_name": f"{issue_key}: {summary}",
            },
        )
        chunks.append(parent_chunk)

        if token_counter.count_tokens(overview_text) > config.max_tokens:
            windows = split_single_block_by_token_window(
                lines=overview_text.splitlines(),
                start_line=1,
                config=config,
                token_counter=token_counter,
            )
            for idx, (w_s, w_e, w_t) in enumerate(windows, start=1):
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=f"Jira Issue {issue_key}: {summary}\n{w_t}",
                        symbol_key=f"jira:{issue_key}:desc:{idx}",
                        start_line=w_s,
                        end_line=w_e,
                        parent_chunk_id=parent_chunk.chunk_id,
                        chunker_name=self.name,
                        metadata={
                            **common_meta,
                            "chunk_role": "jira_issue_segment",
                            "symbol_name": issue_key,
                            "qualified_name": f"{issue_key} (part {idx})",
                        },
                    )
                )

        for c_idx, comment in enumerate(meta.get("comments") or [], start=1):
            body = str(comment.get("body") or "").strip()
            if not body:
                continue
            c_header = (
                f"Jira Comment on {issue_key} by {comment.get('author', 'unknown')} "
                f"({comment.get('created_at', '')}):"
            )
            c_text = f"{c_header}\n{body}"
            if token_counter.count_tokens(c_text) <= config.max_tokens:
                comment_parts = [(1, total_lines, c_text, f"jira:{issue_key}:comment:{c_idx}")]
            else:
                windows = split_single_block_by_token_window(
                    lines=body.splitlines(),
                    start_line=1,
                    config=config,
                    token_counter=token_counter,
                )
                comment_parts = [
                    (w_s, w_e, f"{c_header}\n{w_t}", f"jira:{issue_key}:comment:{c_idx}:{p_idx}")
                    for p_idx, (w_s, w_e, w_t) in enumerate(windows, start=1)
                ]
            for s_l, e_l, part_text, sym_k in comment_parts:
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=part_text,
                        symbol_key=sym_k,
                        start_line=s_l,
                        end_line=e_l,
                        parent_chunk_id=parent_chunk.chunk_id,
                        chunker_name=self.name,
                        metadata={
                            **common_meta,
                            "chunk_role": "jira_comment",
                            "comment_id": str(comment.get("comment_id") or c_idx),
                            "author": comment.get("author", ""),
                            "symbol_name": f"{issue_key} comment {c_idx}",
                            "qualified_name": f"{issue_key} > Comment {c_idx}",
                        },
                    )
                )
        return chunks

    def _chunk_pr(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        pr_number = str(meta.get("pr_number") or meta.get("pr_id") or document.document_id)
        pr_id = str(meta.get("pr_id") or pr_number)
        title = str(meta.get("title") or f"PR #{pr_number}")
        total_lines = max(1, len(document.content.splitlines()))

        lines = [
            f"Pull Request #{pr_number}: {title}",
            f"State: {meta.get('pr_state', '')} | Author: {meta.get('author', '')} | Base: {meta.get('base_branch', '')} <- Head: {meta.get('head_branch', '')}",
        ]
        if meta.get("commit_sha"):
            lines.append(f"Commit SHA: {meta['commit_sha']}")
        if meta.get("updated_at") or meta.get("created_at") or meta.get("merged_at"):
            lines.append(
                f"Timestamps: created={meta.get('created_at', '')}, updated={meta.get('updated_at', '')}, merged={meta.get('merged_at', '')}"
            )
        if meta.get("source_url"):
            lines.append(f"URL: {meta['source_url']}")
        if meta.get("description"):
            lines.append(f"\nDescription:\n{meta['description']}")

        changed_files = meta.get("changed_files") or []
        if changed_files:
            names = [
                str(f.get("filename") or f.get("path") if isinstance(f, dict) else f)
                for f in changed_files[:25]
            ]
            lines.append(f"Changed Files: {', '.join(names)}")

        overview_text = "\n".join(lines).strip()
        common_meta = {
            "source_type": "pull_request",
            "pr_id": pr_id,
            "pr_number": pr_number,
            "commit_sha": meta.get("commit_sha", ""),
            "base_branch": meta.get("base_branch", ""),
            "head_branch": meta.get("head_branch", ""),
            "headings": [f"PR #{pr_number}: {title}"],
            "created_at": meta.get("created_at", ""),
            "updated_at": meta.get("updated_at", ""),
            "timestamp": meta.get("merged_at") or meta.get("updated_at") or meta.get("created_at") or "",
            "permissions": meta.get("permissions") or {},
        }

        chunks: list[CanonicalChunk] = []
        parent_chunk = build_canonical_chunk(
            document=document,
            config=config,
            token_counter=token_counter,
            content=overview_text
            if token_counter.count_tokens(overview_text) <= config.max_tokens
            else "\n".join(overview_text.splitlines()[:8]),
            symbol_key=f"pr:{pr_number}:overview",
            start_line=1,
            end_line=total_lines,
            chunker_name=self.name,
            metadata={
                **common_meta,
                "chunk_role": "pull_request_overview",
                "symbol_name": f"PR #{pr_number}",
                "qualified_name": f"PR #{pr_number}: {title}",
            },
        )
        chunks.append(parent_chunk)

        for idx, file_entry in enumerate(changed_files, start=1):
            if not isinstance(file_entry, dict):
                continue
            fname = str(file_entry.get("filename") or file_entry.get("path") or "")
            patch = str(file_entry.get("patch") or "").strip()
            if not fname or not patch:
                continue
            diff_text = f"PR #{pr_number} diff in {fname} ({file_entry.get('status', 'modified')}):\n{patch}"
            windows = split_single_block_by_token_window(
                lines=diff_text.splitlines(),
                start_line=1,
                config=config,
                token_counter=token_counter,
            )
            for p_idx, (w_s, w_e, w_t) in enumerate(windows, start=1):
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=w_t,
                        symbol_key=f"pr:{pr_number}:diff:{idx}:{fname}:part:{p_idx}",
                        start_line=w_s,
                        end_line=w_e,
                        parent_chunk_id=parent_chunk.chunk_id,
                        chunker_name=self.name,
                        metadata={
                            **common_meta,
                            "chunk_role": "pull_request_diff",
                            "changed_file": fname,
                            "part_index": p_idx,
                            "symbol_name": fname,
                            "qualified_name": f"PR #{pr_number} > {fname}",
                        },
                    )
                )

        for c_idx, comment in enumerate(meta.get("review_comments") or [], start=1):
            if not isinstance(comment, dict):
                continue
            body = str(comment.get("body") or "").strip()
            if not body:
                continue
            text = f"PR #{pr_number} review comment by {comment.get('author', 'reviewer')}:\n{body}"
            chunks.append(
                build_canonical_chunk(
                    document=document,
                    config=config,
                    token_counter=token_counter,
                    content=text,
                    symbol_key=f"pr:{pr_number}:comment:{c_idx}",
                    start_line=1,
                    end_line=total_lines,
                    parent_chunk_id=parent_chunk.chunk_id,
                    chunker_name=self.name,
                    metadata={
                        **common_meta,
                        "chunk_role": "pull_request_review_comment",
                        "symbol_name": f"PR #{pr_number} review {c_idx}",
                        "qualified_name": f"PR #{pr_number} > Review {c_idx}",
                    },
                )
            )
        return chunks

    def _chunk_commit(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        commit_sha = str(meta.get("commit_sha") or document.source_commit_sha or document.document_id)
        title = str(meta.get("title") or commit_sha[:12])
        total_lines = max(1, len(document.content.splitlines()))
        files_changed = meta.get("files_changed") or []

        lines = [
            f"Commit {commit_sha}: {title}",
            f"Author: {meta.get('author', '')} | Timestamp: {meta.get('timestamp', '')}",
        ]
        if meta.get("branch"):
            lines.append(f"Branch: {meta['branch']}")
        if meta.get("source_url"):
            lines.append(f"URL: {meta['source_url']}")
        if meta.get("message"):
            lines.append(f"\nCommit Message:\n{meta['message']}")
        if files_changed:
            names = [
                str(f.get("filename") or f.get("path") if isinstance(f, dict) else f)
                for f in files_changed[:25]
            ]
            lines.append(f"Files Changed: {', '.join(names)}")

        body = "\n".join(lines).strip()
        common_meta = {
            "source_type": "commit",
            "commit_sha": commit_sha,
            "source_commit_sha": commit_sha,
            "author": meta.get("author", ""),
            "branch": meta.get("branch", ""),
            "headings": [f"Commit {commit_sha[:12]}: {title}"],
            "timestamp": meta.get("timestamp", ""),
            "permissions": meta.get("permissions") or {},
        }

        chunks: list[CanonicalChunk] = []
        parent_chunk = build_canonical_chunk(
            document=document,
            config=config,
            token_counter=token_counter,
            content=body
            if token_counter.count_tokens(body) <= config.max_tokens
            else "\n".join(body.splitlines()[:8]),
            symbol_key=f"commit:{commit_sha}:overview",
            start_line=1,
            end_line=total_lines,
            chunker_name=self.name,
            metadata={
                **common_meta,
                "chunk_role": "commit_overview",
                "symbol_name": commit_sha[:12],
                "qualified_name": f"Commit {commit_sha[:12]}: {title}",
            },
        )
        chunks.append(parent_chunk)

        for idx, file_entry in enumerate(files_changed, start=1):
            if not isinstance(file_entry, dict):
                continue
            fname = str(file_entry.get("filename") or file_entry.get("path") or "")
            patch = str(file_entry.get("patch") or "").strip()
            if not fname or not patch:
                continue
            diff_text = f"Commit {commit_sha[:12]} change in {fname}:\n{patch}"
            windows = split_single_block_by_token_window(
                lines=diff_text.splitlines(),
                start_line=1,
                config=config,
                token_counter=token_counter,
            )
            for p_idx, (w_s, w_e, w_t) in enumerate(windows, start=1):
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=w_t,
                        symbol_key=f"commit:{commit_sha}:diff:{idx}:{fname}:part:{p_idx}",
                        start_line=w_s,
                        end_line=w_e,
                        parent_chunk_id=parent_chunk.chunk_id,
                        chunker_name=self.name,
                        metadata={
                            **common_meta,
                            "chunk_role": "commit_diff",
                            "changed_file": fname,
                            "part_index": p_idx,
                            "symbol_name": fname,
                            "qualified_name": f"Commit {commit_sha[:12]} > {fname}",
                        },
                    )
                )
        return chunks
