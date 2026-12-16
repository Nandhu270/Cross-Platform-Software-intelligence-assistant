import { useState } from 'react';
import { CitationList } from './CitationList';
import { FullCodeViewer } from './FullCodeViewer';
import { MarkdownRenderer } from './MarkdownRenderer';

export function ChatMessageBubble({
  message,
  showQuickReplies = false,
  onQuickReply,
  disabled = false,
}) {
  const [copied, setCopied] = useState(false);

  const isUser = message.role === 'user';
  const isInsufficient = message.evidence_status === 'insufficient_context';
  const allReplies = Array.isArray(message.suggested_replies) ? message.suggested_replies : [];
  const suggestedReplies = !isUser && showQuickReplies ? allReplies : [];
  const isClarification = !isUser && allReplies.length > 0;

  async function handleCopyResponse() {
    try {
      await navigator.clipboard?.writeText(message.content || '');
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts
    }
  }

  if (isUser) {
    return (
      <div className="ml-auto max-w-2xl min-w-0 overflow-hidden rounded-2xl border border-indigo-500/35 bg-gradient-to-br from-indigo-950/60 to-slate-900/90 px-4 py-3.5 text-slate-100 shadow-sm">
        <div className="mb-1.5 flex items-center justify-between gap-2 text-[11px]">
          <span className="font-semibold uppercase tracking-wider text-indigo-300">
            You
          </span>
        </div>
        <div className="whitespace-pre-wrap text-sm leading-relaxed text-slate-100">
          {message.content}
        </div>
      </div>
    );
  }

  let statusLabel = 'Grounded in project sources';
  let statusClass = 'border-emerald-500/35 bg-emerald-950/45 text-emerald-300';
  if (isInsufficient) {
    statusLabel = 'Insufficient context';
    statusClass = 'border-amber-500/40 bg-amber-950/50 text-amber-200';
  } else if (isClarification) {
    statusLabel = 'Clarification needed';
    statusClass = 'border-sky-500/40 bg-sky-950/50 text-sky-200';
  }

  return (
    <div className="min-w-0 overflow-hidden rounded-2xl border border-slate-800/90 bg-slate-900/85 p-5 text-slate-100 shadow-md shadow-black/20">
      <div className="mb-3.5 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/70 pb-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-lg border border-indigo-500/40 bg-indigo-500/15 text-[10px] font-bold tracking-tight text-indigo-300">
            AI
          </span>
          <span className="font-semibold uppercase tracking-wider text-slate-200">
            Assistant
          </span>
          <span
            className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${statusClass}`}
          >
            {statusLabel}
          </span>
        </div>

        <div className="flex items-center gap-2.5">
          {message.model_used && (
            <span className="font-mono text-[11px] text-slate-400">
              {message.model_used}
              {message.token_usage?.total_tokens
                ? ` · ${message.token_usage.total_tokens} tokens`
                : ''}
            </span>
          )}
          <button
            type="button"
            onClick={handleCopyResponse}
            className="rounded-md border border-slate-700/80 bg-slate-950/60 px-2 py-0.5 text-[11px] font-medium text-slate-300 hover:border-slate-600 hover:text-white transition"
          >
            {copied ? 'Copied' : 'Copy'}
          </button>
        </div>
      </div>

      <MarkdownRenderer content={message.content} citations={message.citations || []} />

      <FullCodeViewer codeSnippets={message.code_snippets || []} />

      {suggestedReplies.length > 0 && typeof onQuickReply === 'function' && (
        <div className="mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-indigo-500/20 bg-slate-950/50 px-3 py-2.5">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Quick reply:
          </span>
          {suggestedReplies.map((option) => (
            <button
              key={option}
              type="button"
              disabled={disabled}
              onClick={() => onQuickReply(option)}
              className="rounded-lg border border-indigo-500/40 bg-indigo-950/60 px-3 py-1 text-xs font-medium text-indigo-200 hover:border-indigo-400 hover:bg-indigo-900/70 disabled:opacity-50 transition"
            >
              {option}
            </button>
          ))}
        </div>
      )}

      <CitationList citations={message.citations || []} />
    </div>
  );
}
