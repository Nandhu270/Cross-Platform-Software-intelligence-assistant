import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ingestionApi } from '../api/ingestionApi';
import { knowledgeBaseApi } from '../api/knowledgeBaseApi';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { extractApiError } from '../utils/validators';

export function RepositoryDetailPage() {
  const { repoId } = useParams();
  const navigate = useNavigate();

  const [repository, setRepository] = useState(null);
  const [indexStatus, setIndexStatus] = useState(null);

  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [indexing, setIndexing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const isBackgroundRunning = Boolean(
    repository?.is_job_active &&
      (repository?.connection_status === 'syncing' ||
        repository?.sync_progress?.stage === 'indexing_vectors')
  );
  const shouldPoll = Boolean(indexing || syncing || isBackgroundRunning);

  useEffect(() => {
    if (!shouldPoll) {
      return undefined;
    }

    let cancelled = false;
    let timerId = null;

    async function pollStatus() {
      try {
        const [repoData, vectorStats] = await Promise.all([
          ingestionApi.getRepository(repoId),
          knowledgeBaseApi.getRepositoryIndexStatus(repoId).catch(() => null),
        ]);
        if (cancelled) {
          return;
        }
        setRepository(repoData);
        if (vectorStats) {
          setIndexStatus(vectorStats);
        }
        const stillActive = Boolean(
          repoData.is_job_active &&
            (repoData.connection_status === 'syncing' ||
              repoData.sync_progress?.stage === 'indexing_vectors')
        );
        if (!stillActive) {
          setSyncing(false);
          setIndexing(false);
          if (repoData.sync_progress?.stage === 'failed' || (repoData.connection_status === 'failed' && repoData.sync_progress?.stage !== 'completed')) {
            setError(repoData.last_error || repoData.sync_progress?.message || 'Background job failed.');
          } else {
            setError('');
            if (repoData.sync_progress?.message) {
              setSuccess(repoData.sync_progress.message);
            }
          }
          return;
        }
      } catch {
        // Ignore transient polling failures.
      }
      if (!cancelled) {
        timerId = setTimeout(pollStatus, 1500);
      }
    }

    timerId = setTimeout(pollStatus, 1500);

    return () => {
      cancelled = true;
      if (timerId !== null) {
        clearTimeout(timerId);
      }
    };
  }, [shouldPoll, repoId]);

  const loadRepo = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [repoData, vectorStats] = await Promise.all([
        ingestionApi.getRepository(repoId),
        knowledgeBaseApi.getRepositoryIndexStatus(repoId).catch(() => null),
      ]);
      setRepository(repoData);
      setIndexStatus(vectorStats);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [repoId]);

  useEffect(() => {
    loadRepo();
  }, [loadRepo]);

  const role = repository?.current_user_role;
  const canSync = role === 'owner' || role === 'admin' || role === 'member';
  const canDelete = role === 'owner' || role === 'admin';

  async function handleSync() {
    setSyncing(true);
    setError('');
    setSuccess('');
    try {
      const updated = await ingestionApi.syncRepository(repoId);
      setRepository(updated);
      if (updated.connection_status === 'syncing') {
        setSuccess(
          updated.sync_progress?.message ||
            `Started background sync for ${updated.repository_identifier}.`
        );
        return;
      }
      const vectorStats = await knowledgeBaseApi
        .getRepositoryIndexStatus(repoId)
        .catch(() => null);
      setIndexStatus(vectorStats);
      setSuccess(`Synchronized, chunked, and indexed ${updated.repository_identifier} in memory.`);
      setSyncing(false);
    } catch (err) {
      setError(extractApiError(err).message);
      const latestRepo = await ingestionApi.getRepository(repoId).catch(() => null);
      if (latestRepo) {
        setRepository(latestRepo);
      }
      setSyncing(false);
    }
  }

  async function handleIndexToVectorDb() {
    setIndexing(true);
    setError('');
    setSuccess('');
    try {
      const res = await knowledgeBaseApi.indexRepository(repoId);
      setIndexStatus(res);
      if (res.background) {
        setRepository((prev) =>
          prev
            ? {
                ...prev,
                is_job_active: true,
                sync_progress: res.sync_progress || {
                  stage: 'indexing_vectors',
                  message: 'Indexing chunks into Qdrant in background...',
                },
              }
            : prev
        );
        setSuccess('Started background VectorDB indexing. Progress will update automatically.');
        return;
      }
      setSuccess(
        `Indexed ${res.indexed_count} chunks to Qdrant (${res.skipped_count} unchanged skipped).`
      );
      setIndexing(false);
    } catch (err) {
      setError(extractApiError(err).message);
      setIndexing(false);
    }
  }

  async function handleDelete() {
    if (!repository) {
      return;
    }
    setDeleting(true);
    setError('');
    try {
      const projectId = repository.project_id;
      await ingestionApi.deleteRepository(repoId);
      navigate(`/projects/${projectId}/repositories`, { replace: true });
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <AppLayout>
      <div className="space-y-6">
        {repository && (
          <Link
            to={`/projects/${repository.project_id}/repositories`}
            className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
          >
            ← Back to project repositories
          </Link>
        )}

        <Alert variant="error">{error}</Alert>
        <Alert variant="success">{success}</Alert>

        {loading && !repository ? (
          <LoadingSpinner label="Loading repository details..." />
        ) : !repository ? (
          <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-6 text-sm text-slate-300">
            Repository not found or access denied.
          </div>
        ) : (
          <div className="space-y-6">
            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <p className="text-xs font-medium uppercase tracking-wider text-indigo-400">
                    {repository.project_name} · {repository.provider}
                  </p>
                  <h1 className="mt-1 text-2xl font-semibold text-white">
                    {repository.repository_identifier}
                  </h1>
                  <p className="mt-1 text-xs text-slate-400">
                    {repository.repository_url}
                  </p>
                  {repository.github_metadata?.description && (
                    <p className="mt-2 max-w-3xl text-xs text-slate-300">
                      {repository.github_metadata.description}
                    </p>
                  )}
                  {(repository.github_metadata?.primary_language ||
                    repository.github_metadata?.topics?.length > 0 ||
                    repository.github_metadata?.license_name) && (
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      {repository.github_metadata?.primary_language && (
                        <span className="rounded-full border border-indigo-500/40 bg-indigo-950/50 px-2.5 py-0.5 text-[11px] font-medium text-indigo-200">
                          {repository.github_metadata.primary_language}
                        </span>
                      )}
                      {repository.github_metadata?.license_name && (
                        <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-[11px] text-slate-300">
                          {repository.github_metadata.license_name}
                        </span>
                      )}
                      {(repository.github_metadata?.topics || []).slice(0, 8).map((topic) => (
                        <span
                          key={topic}
                          className="rounded-full border border-slate-700/80 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-400"
                        >
                          #{topic}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium capitalize text-slate-200">
                    Status: {repository.connection_status}
                  </span>
                  {indexStatus && (
                    <span className="rounded-full border border-emerald-500/40 bg-emerald-950/50 px-3 py-1 text-xs font-medium text-emerald-200">
                      VectorDB: {indexStatus.indexed_count} indexed
                      {indexStatus.on_demand_count > 0
                        ? ` (${indexStatus.on_demand_count} cached)`
                        : ''}
                    </span>
                  )}
                  <Link
                    to={`/projects/${repository.project_id}/chat`}
                    className="rounded-lg border border-indigo-500/50 bg-indigo-950/60 px-3.5 py-1.5 text-xs font-semibold text-indigo-200 hover:bg-indigo-900/60 transition"
                  >
                    AI Assistant
                  </Link>
                  {canSync && (
                    <>
                      <button
                        type="button"
                        onClick={handleIndexToVectorDb}
                        disabled={indexing || syncing || isBackgroundRunning}
                        className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-1.5 text-xs font-semibold text-slate-100 hover:bg-slate-700 disabled:opacity-60 transition"
                      >
                        {indexing || repository.sync_progress?.stage === 'indexing_vectors'
                          ? 'Indexing...'
                          : 'Re-index VectorDB'}
                      </button>
                      <button
                        type="button"
                        onClick={handleSync}
                        disabled={syncing || indexing || isBackgroundRunning}
                        className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
                      >
                        {syncing || isBackgroundRunning
                          ? 'Syncing...'
                          : repository.connection_status === 'syncing'
                          ? 'Retry Re-sync'
                          : 'Re-sync'}
                      </button>
                    </>
                  )}
                  {canDelete && (
                    <button
                      type="button"
                      onClick={handleDelete}
                      disabled={deleting}
                      className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3.5 py-1.5 text-xs font-semibold text-rose-200 hover:bg-rose-900/50 disabled:opacity-60 transition"
                    >
                      {deleting ? 'Removing...' : 'Disconnect'}
                    </button>
                  )}
                </div>
              </div>

              {repository.last_error && (
                <Alert variant="error">
                  Last ingestion error: {repository.last_error}
                </Alert>
              )}

              {(isBackgroundRunning ||
                repository.connection_status === 'syncing' ||
                repository.sync_progress?.stage === 'indexing_vectors') && (
                <div className="rounded-xl border border-indigo-500/40 bg-indigo-950/30 p-4 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-semibold text-indigo-200">
                      {repository.sync_progress?.message ||
                        (repository.is_job_active === false
                          ? 'Previous sync was interrupted. Click Retry Re-sync or Re-index VectorDB to continue.'
                          : 'Synchronizing repository in background...')}
                    </span>
                    <span className="font-mono text-[11px] uppercase tracking-wider text-indigo-300">
                      {repository.sync_progress?.stage || repository.connection_status}
                    </span>
                  </div>
                  {(repository.sync_progress?.chunks_total > 0 ||
                    repository.sync_progress?.files_processed > 0) && (
                    <div className="space-y-1.5">
                      {repository.sync_progress?.chunks_total > 0 && (
                        <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
                          <div
                            className="h-full bg-indigo-500 transition-all duration-300"
                            style={{
                              width: `${Math.min(
                                100,
                                Math.round(
                                  ((repository.sync_progress.chunks_indexed || 0) /
                                    Math.max(1, repository.sync_progress.chunks_total)) *
                                    100
                                )
                              )}%`,
                            }}
                          />
                        </div>
                      )}
                      <div className="flex flex-wrap gap-4 text-[11px] text-slate-300">
                        {repository.sync_progress?.files_processed > 0 && (
                          <span>
                            Files parsed: {repository.sync_progress.files_processed}
                            {repository.sync_progress.files_total
                              ? ` / ${repository.sync_progress.files_total}`
                              : ''}
                          </span>
                        )}
                        {repository.sync_progress?.chunks_generated > 0 && (
                          <span>
                            Chunks generated: {repository.sync_progress.chunks_generated}
                          </span>
                        )}
                        {repository.sync_progress?.chunks_total > 0 && (
                          <span>
                            Qdrant indexed: {repository.sync_progress.chunks_indexed || 0} /{' '}
                            {repository.sync_progress.chunks_total}
                          </span>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
                  <p className="text-[11px] text-slate-400">Default Branch</p>
                  <p className="mt-1 text-sm font-semibold text-white">
                    {repository.default_branch || '—'}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
                  <p className="text-[11px] text-slate-400">Latest Commit</p>
                  <p className="mt-1 font-mono text-xs text-slate-200">
                    {repository.latest_commit_sha
                      ? repository.latest_commit_sha.slice(0, 12)
                      : '—'}
                  </p>
                  {repository.latest_commit_date && (
                    <p className="mt-1 text-[11px] text-slate-400">
                      {new Date(repository.latest_commit_date).toLocaleString()}
                    </p>
                  )}
                  {repository.latest_commit_author && (
                    <p className="mt-0.5 truncate text-[11px] text-slate-400">
                      by {repository.latest_commit_author}
                    </p>
                  )}
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
                  <p className="text-[11px] text-slate-400">Files Processed (In Memory)</p>
                  <p className="mt-1 text-sm font-semibold text-emerald-300">
                    {repository.stored_files}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
                  <p className="text-[11px] text-slate-400">Skipped Files</p>
                  <p className="mt-1 text-sm font-semibold text-amber-300">
                    {repository.skipped_files}
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/50 p-3">
                  <p className="text-[11px] text-slate-400">GitHub Activity</p>
                  <p className="mt-1 text-xs font-medium text-slate-200">
                    ★ {repository.github_metadata?.stargazers_count ?? 0} · Forks{' '}
                    {repository.github_metadata?.forks_count ?? 0} · Issues{' '}
                    {repository.github_metadata?.open_issues_count ?? 0}
                  </p>
                  <p className="mt-1 text-[11px] text-slate-400">
                    Ignored paths: {repository.ignored_files_count}
                  </p>
                </div>
              </div>

              {repository.latest_commit_message && (
                <div className="rounded-xl border border-slate-800 bg-slate-950/50 px-4 py-2.5 text-xs text-slate-300">
                  <span className="font-semibold text-slate-400">Latest commit message: </span>
                  <span>{repository.latest_commit_message.split('\n')[0]}</span>
                </div>
              )}
            </section>
          </div>
        )}
      </div>
    </AppLayout>
  );
}
