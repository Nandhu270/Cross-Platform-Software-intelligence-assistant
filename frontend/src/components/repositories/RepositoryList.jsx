import { Link } from 'react-router-dom';

const STATUS_BADGE = {
  synced: 'border-emerald-500/40 bg-emerald-950/50 text-emerald-300',
  syncing: 'border-indigo-500/40 bg-indigo-950/50 text-indigo-300',
  connected: 'border-indigo-500/40 bg-indigo-950/50 text-indigo-300',
  pending: 'border-slate-700 bg-slate-800 text-slate-300',
  failed: 'border-rose-500/40 bg-rose-950/50 text-rose-300',
};

export function RepositoryList({ repositories, canSync = false, syncingId = '', onSync }) {
  if (!repositories || repositories.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center">
        <p className="text-sm font-medium text-slate-200">
          No repositories connected to this project yet.
        </p>
        <p className="mt-1 text-xs text-slate-400">
          Connect a public or authorized private GitHub repository to ingest
          source files.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {repositories.map((repo) => (
        <div
          key={repo.id}
          className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-3"
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <Link
                to={`/repositories/${repo.id}`}
                className="text-base font-semibold text-white hover:text-indigo-300 transition"
              >
                {repo.repository_identifier}
              </Link>
              <p className="mt-0.5 text-xs text-slate-400">
                {repo.repository_url}
              </p>
            </div>

            <div className="flex items-center gap-2">
              <span
                className={`rounded-full border px-2.5 py-0.5 text-xs font-medium capitalize ${
                  STATUS_BADGE[repo.connection_status] || STATUS_BADGE.pending
                }`}
              >
                {repo.connection_status}
              </span>
              {canSync && onSync && (
                <button
                  type="button"
                  onClick={() => onSync(repo.id)}
                  disabled={syncingId === repo.id}
                  className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-60 transition"
                >
                  {syncingId === repo.id ? 'Syncing...' : 'Sync'}
                </button>
              )}
              <Link
                to={`/repositories/${repo.id}`}
                className="rounded-lg bg-indigo-600/20 border border-indigo-500/40 px-3 py-1 text-xs font-medium text-indigo-300 hover:bg-indigo-600/30 transition"
              >
                Details
              </Link>
            </div>
          </div>

          <div className="flex flex-wrap gap-4 text-xs text-slate-400">
            <span>Branch: {repo.default_branch || '—'}</span>
            <span>
              Commit:{' '}
              {repo.latest_commit_sha
                ? repo.latest_commit_sha.slice(0, 8)
                : '—'}
            </span>
            <span>Stored files: {repo.stored_files ?? 0}</span>
            <span>Skipped files: {repo.skipped_files ?? 0}</span>
            <span>Ignored paths: {repo.ignored_files_count ?? 0}</span>
          </div>

          {repo.last_error && (
            <div className="rounded-lg border border-rose-500/30 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
              {repo.last_error}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
