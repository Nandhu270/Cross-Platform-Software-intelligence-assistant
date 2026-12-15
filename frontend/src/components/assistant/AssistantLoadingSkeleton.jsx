export function AssistantLoadingSkeleton({
  label = 'Analyzing project sources and synthesizing response...',
}) {
  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={label}
      className="rounded-2xl border border-indigo-500/30 bg-slate-900/90 p-5 shadow-lg shadow-black/20"
    >
      <div className="mb-4 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="relative flex h-6 w-6 items-center justify-center rounded-lg bg-indigo-500/20 border border-indigo-400/40">
            <span className="h-2 w-2 animate-ping rounded-full bg-indigo-400 opacity-75" />
            <span className="absolute h-2 w-2 rounded-full bg-indigo-300" />
          </span>
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            Assistant
          </span>
          <span className="rounded-full border border-indigo-500/30 bg-indigo-950/60 px-2.5 py-0.5 text-[11px] font-medium text-indigo-200">
            {label}
          </span>
        </div>
        <div className="h-3 w-24 animate-pulse rounded bg-slate-800" />
      </div>

      <div className="space-y-3 animate-pulse">
        <div className="h-4 w-2/5 rounded-md bg-slate-800" />
        <div className="space-y-2 pt-1">
          <div className="h-3.5 w-full rounded bg-slate-800/80" />
          <div className="h-3.5 w-11/12 rounded bg-slate-800/80" />
          <div className="h-3.5 w-4/5 rounded bg-slate-800/70" />
        </div>
        <div className="space-y-2 pl-3 pt-1">
          <div className="h-3 w-3/4 rounded bg-slate-800/60" />
          <div className="h-3 w-2/3 rounded bg-slate-800/60" />
        </div>
        <div className="mt-4 flex flex-wrap gap-2 border-t border-slate-800/80 pt-3">
          <div className="h-7 w-48 rounded-lg bg-slate-800/70" />
          <div className="h-7 w-36 rounded-lg bg-slate-800/50" />
        </div>
      </div>
    </div>
  );
}
