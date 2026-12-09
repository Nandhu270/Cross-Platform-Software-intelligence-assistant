import { CitationList } from './CitationList';

export function ChatMessageBubble({ message }) {
  const isUser = message.role === 'user';
  const isInsufficient = message.evidence_status === 'insufficient_context';

  return (
    <div
      className={`rounded-2xl border p-4 ${
        isUser
          ? 'ml-auto max-w-2xl border-indigo-500/30 bg-indigo-950/40 text-slate-100'
          : 'border-slate-800 bg-slate-900/80 text-slate-100'
      }`}
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-2">
          <span className="font-semibold uppercase tracking-wide text-slate-300">
            {isUser ? 'You' : 'Assistant'}
          </span>
          {!isUser && (
            <span
              className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                isInsufficient
                  ? 'border-amber-500/40 bg-amber-950/50 text-amber-200'
                  : 'border-emerald-500/40 bg-emerald-950/50 text-emerald-200'
              }`}
            >
              {isInsufficient ? 'Insufficient context' : 'Grounded in project sources'}
            </span>
          )}
        </div>

        {!isUser && message.model_used && (
          <span className="font-mono text-[11px] text-slate-400">
            {message.model_used}
            {message.token_usage?.total_tokens
              ? ` · ${message.token_usage.total_tokens} tokens`
              : ''}
          </span>
        )}
      </div>

      <div className="whitespace-pre-wrap text-sm leading-relaxed text-slate-100">
        {message.content}
      </div>

      {!isUser && <CitationList citations={message.citations || []} />}
    </div>
  );
}
