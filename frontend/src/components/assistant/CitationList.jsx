import { useState } from 'react';
import { Link } from 'react-router-dom';

function buildFallbackInternalUrl(citation) {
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

function getDirectGithubUrl(citation) {
  const url = String(citation?.github_url || citation?.source_url || '').trim();
  if (url.startsWith('http://') || url.startsWith('https://')) {
    return url;
  }
  return '';
}

function getGroupKey(citation) {
  const githubUrl = getDirectGithubUrl(citation);
  if (githubUrl) {
    return `url:${githubUrl.split('#')[0]}`;
  }
  return `file:${citation.repository_id || 'proj'}:${citation.file_path || citation.label}`;
}

function bundleCitations(list) {
  const groups = new Map();
  for (const citation of list) {
    const key = getGroupKey(citation);
    if (!groups.has(key)) {
      groups.set(key, {
        key,
        filePath: citation.file_path,
        language: citation.language,
        documentType: citation.document_type,
        prNumber: citation.pr_number,
        issueKey: citation.issue_key,
        githubUrl: getDirectGithubUrl(citation),
        internalUrl: buildFallbackInternalUrl(citation),
        referenced: Boolean(citation.referenced_in_answer),
        items: [citation],
      });
    } else {
      const entry = groups.get(key);
      entry.items.push(citation);
      if (citation.referenced_in_answer) {
        entry.referenced = true;
      }
      if (!entry.githubUrl) {
        entry.githubUrl = getDirectGithubUrl(citation);
      }
    }
  }
  return Array.from(groups.values());
}

function formatLineSpans(items) {
  const spans = [];
  const seen = new Set();
  for (const item of items) {
    const start = Number(item.start_line || 0);
    const end = Number(item.end_line || start);
    if (start <= 0) continue;
    const span = end > start ? `${start}-${end}` : `${start}`;
    if (!seen.has(span)) {
      seen.add(span);
      spans.push(span);
    }
  }
  return spans.join(', ');
}

function BundledSourceRow({ bundle }) {
  const labels = bundle.items.map((item) => item.label).filter(Boolean);
  const labelBadge =
    labels.length > 6
      ? `[${labels[0]}..${labels[labels.length - 1]}]`
      : `[${labels.join(', ')}]`;
  const lineSpans = formatLineSpans(bundle.items);
  const primaryItem = bundle.items[0];
  const symbol =
    bundle.items.length === 1
      ? primaryItem.qualified_name || primaryItem.symbol_name
      : `${bundle.items.length} excerpts`;

  const displayLocation = lineSpans
    ? `${bundle.filePath}:${lineSpans}`
    : bundle.filePath;

  const badgeTone = bundle.referenced
    ? 'border-indigo-500/40 bg-indigo-950/35 hover:border-indigo-400/70'
    : 'border-slate-800 bg-slate-950/60 hover:border-slate-700';

  return (
    <div
      className={`flex min-w-0 max-w-full flex-wrap items-center justify-between gap-2.5 overflow-hidden rounded-xl border px-3 py-2 text-xs transition ${badgeTone}`}
    >
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
        <span className="inline-flex shrink-0 items-center rounded-md border border-indigo-500/35 bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-indigo-300">
          {labelBadge}
        </span>

        {bundle.githubUrl ? (
          <a
            href={bundle.githubUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="min-w-0 max-w-full truncate font-mono text-xs font-medium text-slate-100 hover:text-indigo-300 transition"
            title={`Open ${displayLocation} on GitHub`}
          >
            {displayLocation}
          </a>
        ) : bundle.internalUrl ? (
          <Link
            to={bundle.internalUrl}
            className="min-w-0 max-w-full truncate font-mono text-xs font-medium text-slate-100 hover:text-indigo-300 transition"
            title={`Open ${displayLocation}`}
          >
            {displayLocation}
          </Link>
        ) : (
          <span className="min-w-0 max-w-full truncate font-mono text-xs text-slate-200">
            {displayLocation}
          </span>
        )}

        {symbol && (
          <span className="truncate text-[11px] text-slate-400">· {symbol}</span>
        )}

        {bundle.language && bundle.language !== 'unknown' && (
          <span className="rounded-md bg-slate-800/90 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-slate-300">
            {bundle.language}
          </span>
        )}
      </div>

      {bundle.githubUrl && (
        <a
          href={bundle.githubUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-indigo-300 hover:border-indigo-500/60 hover:bg-indigo-950/60 hover:text-indigo-200 transition"
        >
          <span>
            {bundle.documentType === 'jira_issue'
              ? 'Jira'
              : bundle.githubUrl.includes('github.com')
                ? 'GitHub'
                : 'Source'}
          </span>
          <span aria-hidden="true">↗</span>
        </a>
      )}
    </div>
  );
}

export function CitationList({ citations = [] }) {
  const [showOtherSources, setShowOtherSources] = useState(false);

  if (!citations.length) {
    return null;
  }

  const citedRaw = citations.filter((c) => c.referenced_in_answer);
  const unreferencedRaw = citations.filter((c) => !c.referenced_in_answer);

  const primaryBundles = bundleCitations(citedRaw.length > 0 ? citedRaw : citations);
  const secondaryBundles = citedRaw.length > 0 ? bundleCitations(unreferencedRaw) : [];

  return (
    <div className="mt-4 border-t border-slate-800/80 pt-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            {citedRaw.length > 0 ? 'Cited Sources' : 'Retrieved Sources'} ({primaryBundles.length})
          </span>
          {citedRaw.length === 0 && unreferencedRaw.length > 0 && (
            <span className="text-[11px] text-slate-500">
              Bundled from {citations.length} chunks
            </span>
          )}
        </div>

        {secondaryBundles.length > 0 && (
          <button
            type="button"
            onClick={() => setShowOtherSources((prev) => !prev)}
            className="rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-1 text-[11px] font-medium text-slate-400 hover:border-slate-700 hover:text-slate-200 transition"
          >
            {showOtherSources
              ? `Hide ${secondaryBundles.length} other context ${secondaryBundles.length === 1 ? 'source' : 'sources'}`
              : `+ ${secondaryBundles.length} additional context ${secondaryBundles.length === 1 ? 'source' : 'sources'}`}
          </button>
        )}
      </div>

      <div className="space-y-1.5">
        {primaryBundles.map((bundle) => (
          <BundledSourceRow key={bundle.key} bundle={bundle} />
        ))}
      </div>

      {showOtherSources && secondaryBundles.length > 0 && (
        <div className="mt-2.5 space-y-1.5 border-t border-slate-800/60 pt-2.5">
          <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Additional retrieved context ({secondaryBundles.length})
          </p>
          {secondaryBundles.map((bundle) => (
            <BundledSourceRow key={`sec-${bundle.key}`} bundle={bundle} />
          ))}
        </div>
      )}
    </div>
  );
}
