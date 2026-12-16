import { useState } from 'react';

function SingleCodeViewer({ snippet }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const content = String(snippet?.content || '');
  const lines = content.split('\n');
  const startLine = Number(snippet?.start_line || 1);
  const endLine = Number(snippet?.end_line || startLine + lines.length - 1);
  const shownLines = Number(snippet?.shown_line_count || lines.length);
  const totalLines = Number(snippet?.line_count || lines.length);
  const isSliced = startLine > 1;

  async function handleCopy() {
    try {
      await navigator.clipboard?.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts
    }
  }

  return (
    <div className="min-w-0 overflow-hidden rounded-2xl border border-slate-700/80 bg-slate-950 shadow-md">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/95 px-4 py-2.5 text-xs">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-slate-500 font-mono">&lt;/&gt;</span>
          <span className="truncate font-mono font-semibold text-slate-100" title={snippet.file_path}>
            {snippet.file_path}
          </span>
          {snippet.language && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-indigo-300">
              {snippet.language}
            </span>
          )}
          <span className="rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] font-medium text-slate-300">
            {isSliced
              ? `Lines ${startLine}-${endLine} (${totalLines})`
              : snippet.truncated
                ? `${shownLines} of ${totalLines} lines`
                : `${totalLines} ${totalLines === 1 ? 'line' : 'lines'}`}
          </span>
          {snippet.commit_sha && (
            <span className="font-mono text-[10px] text-slate-400">
              @{snippet.commit_sha}
            </span>
          )}
          {snippet.source === 'chunks' && (
            <span className="rounded border border-amber-500/30 bg-amber-950/40 px-1.5 py-0.5 text-[10px] text-amber-200">
              From indexed chunks
            </span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:text-white transition"
          >
            {expanded ? 'Collapse' : 'Expand'}
          </button>
          <button
            type="button"
            onClick={handleCopy}
            className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-slate-500 hover:text-white transition"
          >
            {copied ? 'Copied' : 'Copy code'}
          </button>
          {snippet.github_url && (
            <a
              href={snippet.github_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-indigo-500/40 bg-indigo-950/50 px-2.5 py-1 text-[11px] font-medium text-indigo-200 hover:border-indigo-400 hover:bg-indigo-900/60 transition"
            >
              <span>GitHub</span>
              <span aria-hidden="true">↗</span>
            </a>
          )}
        </div>
      </div>

      <div
        data-testid="scrollable-code-viewer"
        className={`code-scroll overflow-y-auto overflow-x-auto bg-slate-950/95 py-2.5 font-mono text-xs leading-relaxed ${
          expanded ? 'max-h-[75vh]' : 'max-h-[380px]'
        }`}
      >
        <table className="min-w-full border-collapse">
          <tbody>
            {lines.map((line, idx) => (
              <tr key={idx} className="hover:bg-slate-900/50">
                <td className="select-none border-r border-slate-800/80 px-3 py-0.5 text-right align-top text-[11px] text-slate-500">
                  {startLine + idx}
                </td>
                <td className="whitespace-pre px-3.5 py-0.5 text-slate-100">
                  {line || ' '}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {snippet.truncated && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-amber-500/30 bg-amber-950/30 px-3.5 py-2 text-[11px] text-amber-200">
          <span>
            Displayed first {shownLines} of {totalLines} lines (150 KB chat viewer cap).
          </span>
          {snippet.github_url && (
            <a
              href={snippet.github_url}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium underline hover:text-amber-100"
            >
              Open complete file on GitHub ↗
            </a>
          )}
        </div>
      )}
    </div>
  );
}

export function FullCodeViewer({ codeSnippets = [] }) {
  if (!Array.isArray(codeSnippets) || codeSnippets.length === 0) {
    return null;
  }

  return (
    <div className="mt-4 space-y-3">
      {codeSnippets.map((snippet, index) => (
        <SingleCodeViewer
          key={`${snippet.file_path || 'snippet'}-${index}`}
          snippet={snippet}
        />
      ))}
    </div>
  );
}
