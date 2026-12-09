import { Link } from 'react-router-dom';

function buildCitationUrl(citation) {
  if (!citation.repository_id || !citation.document_id) {
    return null;
  }
  const params = new URLSearchParams({
    fileId: citation.document_id,
    startLine: String(citation.start_line || 1),
    endLine: String(citation.end_line || citation.start_line || 1),
  });
  return `/repositories/${citation.repository_id}?${params.toString()}`;
}

export function CitationList({ citations = [] }) {
  if (!citations.length) {
    return null;
  }

  return (
    <div className="mt-3 border-t border-slate-800 pt-3">
      <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
        Sources ({citations.length})
      </p>
      <div className="flex flex-wrap gap-2">
        {citations.map((citation, index) => {
          const url = buildCitationUrl(citation);
          const location = `${citation.file_path}:${citation.start_line}-${citation.end_line}`;
          const symbol = citation.qualified_name || citation.symbol_name;
          const badgeClass = citation.referenced_in_answer
            ? 'border-indigo-500/50 bg-indigo-950/50 text-indigo-200 hover:border-indigo-400'
            : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-500';

          const inner = (
            <>
              <span className="font-semibold text-indigo-300">[{citation.label}]</span>
              <span className="font-mono">{location}</span>
              {symbol && <span className="text-slate-400">· {symbol}</span>}
              {citation.language && (
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                  {citation.language}
                </span>
              )}
            </>
          );

          if (url) {
            return (
              <Link
                key={`${citation.chunk_id || citation.label}-${index}`}
                to={url}
                className={`inline-flex flex-wrap items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs transition ${badgeClass}`}
                title={`Open ${location}`}
              >
                {inner}
              </Link>
            );
          }

          return (
            <span
              key={`${citation.chunk_id || citation.label}-${index}`}
              className={`inline-flex flex-wrap items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs ${badgeClass}`}
            >
              {inner}
            </span>
          );
        })}
      </div>
    </div>
  );
}
