import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { ingestionApi } from '../api/ingestionApi';
import { knowledgeBaseApi } from '../api/knowledgeBaseApi';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { extractApiError } from '../utils/validators';

export function RepositoryDetailPage() {
  const { repoId } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();

  const targetFileId = searchParams.get('fileId') || '';
  const highlightStartLine = Number(searchParams.get('startLine') || 0);
  const highlightEndLine = Number(searchParams.get('endLine') || 0);

  const [repository, setRepository] = useState(null);
  const [files, setFiles] = useState([]);
  const [indexStatus, setIndexStatus] = useState(null);
  const [statusFilter, setStatusFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');

  const [selectedFile, setSelectedFile] = useState(null);
  const [selectedContent, setSelectedContent] = useState('');
  const [loadingContent, setLoadingContent] = useState(false);

  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [indexing, setIndexing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [activeTab, setActiveTab] = useState('files');
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const isBackgroundRunning = Boolean(
    repository?.is_job_active &&
      (repository?.connection_status === 'syncing' ||
        repository?.sync_progress?.stage === 'indexing_vectors')
  );

  useEffect(() => {
    if (!isBackgroundRunning && !indexing && !syncing) {
      return undefined;
    }
    if (repository && repository.connection_status !== 'syncing' && repository.sync_progress?.stage !== 'indexing_vectors' && !repository.is_job_active) {
      return undefined;
    }

    const timer = setInterval(async () => {
      try {
        const [repoData, vectorStats] = await Promise.all([
          ingestionApi.getRepository(repoId),
          knowledgeBaseApi.getRepositoryIndexStatus(repoId).catch(() => null),
        ]);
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
          const refreshedFiles = await ingestionApi
            .listRepositoryFiles(repoId, {
              ...(statusFilter ? { status: statusFilter } : {}),
              ...(searchQuery.trim() ? { q: searchQuery.trim() } : {}),
            })
            .catch(() => null);
          if (refreshedFiles) {
            setFiles(refreshedFiles);
          }
          if (repoData.connection_status === 'failed' || repoData.sync_progress?.stage === 'failed') {
            setError(repoData.last_error || repoData.sync_progress?.message || 'Background job failed.');
          } else if (repoData.sync_progress?.message) {
            setSuccess(repoData.sync_progress.message);
          }
        }
      } catch {
        // Ignore transient polling failures.
      }
    }, 1500);

    return () => clearInterval(timer);
  }, [
    isBackgroundRunning,
    indexing,
    syncing,
    repoId,
    repository,
    statusFilter,
    searchQuery,
  ]);

  const loadRepoAndFiles = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [repoData, fileList, vectorStats] = await Promise.all([
        ingestionApi.getRepository(repoId),
        ingestionApi.listRepositoryFiles(repoId, {
          ...(statusFilter ? { status: statusFilter } : {}),
          ...(searchQuery.trim() ? { q: searchQuery.trim() } : {}),
        }),
        knowledgeBaseApi.getRepositoryIndexStatus(repoId).catch(() => null),
      ]);
      setRepository(repoData);
      setFiles(fileList);
      setIndexStatus(vectorStats);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [repoId, statusFilter, searchQuery]);

  useEffect(() => {
    loadRepoAndFiles();
  }, [loadRepoAndFiles]);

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
      const [refreshedFiles, vectorStats] = await Promise.all([
        ingestionApi.listRepositoryFiles(repoId),
        knowledgeBaseApi.getRepositoryIndexStatus(repoId).catch(() => null),
      ]);
      setFiles(refreshedFiles);
      setIndexStatus(vectorStats);
      setSuccess(`Synchronized, chunked, and updated ${updated.repository_identifier}.`);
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

  const handlePreviewFile = useCallback(async (file) => {
    if (file.processing_status !== 'stored') {
      return;
    }
    setLoadingContent(true);
    setSelectedFile(file);
    setSelectedContent('');
    setError('');
    try {
      const data = await ingestionApi.getSourceFileContent(repoId, file.id);
      setSelectedContent(data.content);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoadingContent(false);
    }
  }, [repoId]);

  useEffect(() => {
    if (!targetFileId || files.length === 0) {
      return;
    }
    const matched = files.find((item) => item.id === targetFileId);
    if (matched && selectedFile?.id !== matched.id) {
      handlePreviewFile(matched);
    }
  }, [targetFileId, files, selectedFile?.id, handlePreviewFile]);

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
                  <p className="text-[11px] text-slate-400">Stored Files</p>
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

            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
                <div className="flex flex-wrap items-center gap-2">
                  {[
                    { id: 'files', label: `Ingested Files (${files.length})` },
                    {
                      id: 'commits',
                      label: `Commits (${(repository.github_metadata?.recent_commits || []).length})`,
                    },
                    {
                      id: 'pulls',
                      label: `Pull Requests (${(repository.github_metadata?.recent_pull_requests || []).length})`,
                    },
                    {
                      id: 'issues',
                      label: `Issues (${(repository.github_metadata?.recent_issues || []).length})`,
                    },
                    {
                      id: 'branches',
                      label: `Branches (${(repository.github_metadata?.branches || []).length}) · Releases (${(repository.github_metadata?.releases || []).length})`,
                    },
                    {
                      id: 'insights',
                      label: 'Insights & CI',
                    },
                  ].map((tab) => (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => setActiveTab(tab.id)}
                      className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                        activeTab === tab.id
                          ? 'bg-indigo-600 text-white'
                          : 'border border-slate-800 bg-slate-950/60 text-slate-300 hover:bg-slate-800'
                      }`}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>

                {activeTab === 'files' && (
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="search"
                      aria-label="Filter files by path"
                      placeholder="Filter by file path..."
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 placeholder-slate-500"
                    />
                    <select
                      aria-label="Filter by ingestion status"
                      value={statusFilter}
                      onChange={(e) => setStatusFilter(e.target.value)}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                    >
                      <option value="">All statuses</option>
                      <option value="stored">Stored</option>
                      <option value="skipped_binary">Skipped (Binary)</option>
                      <option value="skipped_large">Skipped (Large)</option>
                    </select>
                  </div>
                )}
              </div>

              {activeTab === 'files' &&
                (files.length === 0 ? (
                  <p className="text-sm text-slate-400">
                    No source files match the current filter.
                  </p>
                ) : (
                  <div className="overflow-x-auto rounded-xl border border-slate-800">
                    <table className="w-full text-left text-xs">
                      <thead className="bg-slate-950/70 text-slate-400">
                        <tr>
                          <th className="px-4 py-2.5 font-medium">File Path</th>
                          <th className="px-4 py-2.5 font-medium">Language</th>
                          <th className="px-4 py-2.5 font-medium">Size</th>
                          <th className="px-4 py-2.5 font-medium">Status</th>
                          <th className="px-4 py-2.5 font-medium">Action</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800">
                        {files.map((file) => (
                          <tr key={file.id} className="hover:bg-slate-800/40">
                            <td className="px-4 py-2.5 font-mono text-slate-200">
                              {file.file_path}
                            </td>
                            <td className="px-4 py-2.5 text-slate-300">
                              {file.detected_language}
                            </td>
                            <td className="px-4 py-2.5 text-slate-400">
                              {file.file_size} B
                            </td>
                            <td className="px-4 py-2.5">
                              <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] text-slate-200">
                                {file.processing_status}
                              </span>
                            </td>
                            <td className="px-4 py-2.5">
                              {file.processing_status === 'stored' ? (
                                <button
                                  type="button"
                                  onClick={() => handlePreviewFile(file)}
                                  className="text-indigo-400 hover:text-indigo-300 font-medium"
                                >
                                  View
                                </button>
                              ) : (
                                <span className="text-slate-500">
                                  {file.skip_reason || 'Skipped'}
                                </span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ))}

              {activeTab === 'commits' && (
                <div className="space-y-2">
                  {(repository.github_metadata?.recent_commits || []).length === 0 ? (
                    <p className="text-sm text-slate-400">
                      No commits captured yet. Click Re-sync to fetch recent commits.
                    </p>
                  ) : (
                    (repository.github_metadata?.recent_commits || []).map((c) => (
                      <div
                        key={c.sha}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-2.5 text-xs"
                      >
                        <div className="min-w-0 space-y-0.5">
                          <p className="font-medium text-slate-100">{c.message}</p>
                          <p className="text-[11px] text-slate-400">
                            <span className="font-mono text-indigo-300">{c.short_sha}</span>
                            {c.author ? ` · ${c.author}` : ''}
                            {c.date ? ` · ${new Date(c.date).toLocaleString()}` : ''}
                            {c.files_changed_count > 0
                              ? ` · ${c.files_changed_count} files`
                              : ''}
                          </p>
                          {c.files_preview?.length > 0 && (
                            <p className="truncate font-mono text-[10px] text-slate-500">
                              {c.files_preview.join(', ')}
                            </p>
                          )}
                        </div>
                        {c.html_url && (
                          <a
                            href={c.html_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-indigo-400 hover:text-indigo-300 font-medium shrink-0"
                          >
                            View commit ↗
                          </a>
                        )}
                      </div>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'pulls' && (
                <div className="space-y-2">
                  {(repository.github_metadata?.recent_pull_requests || []).length === 0 ? (
                    <p className="text-sm text-slate-400">
                      No pull requests captured yet.
                    </p>
                  ) : (
                    (repository.github_metadata?.recent_pull_requests || []).map((pr) => (
                      <div
                        key={pr.number}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-2.5 text-xs"
                      >
                        <div className="min-w-0 space-y-0.5">
                          <p className="font-medium text-slate-100">
                            #{pr.number} {pr.title}
                          </p>
                          <p className="text-[11px] text-slate-400">
                            <span className="capitalize">{pr.merged_at ? 'merged' : pr.state}</span>
                            {pr.author ? ` · ${pr.author}` : ''}
                            {pr.head_branch && pr.base_branch
                              ? ` · ${pr.head_branch} -> ${pr.base_branch}`
                              : ''}
                            {pr.updated_at ? ` · ${new Date(pr.updated_at).toLocaleString()}` : ''}
                            {pr.changed_files_count > 0
                              ? ` · ${pr.changed_files_count} files`
                              : ''}
                            {pr.comments_count > 0
                              ? ` · ${pr.comments_count} comments`
                              : ''}
                          </p>
                          {pr.files_preview?.length > 0 && (
                            <p className="truncate font-mono text-[10px] text-slate-500">
                              {pr.files_preview.join(', ')}
                            </p>
                          )}
                        </div>
                        {pr.html_url && (
                          <a
                            href={pr.html_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-indigo-400 hover:text-indigo-300 font-medium shrink-0"
                          >
                            View PR ↗
                          </a>
                        )}
                      </div>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'issues' && (
                <div className="space-y-2">
                  {(repository.github_metadata?.recent_issues || []).length === 0 ? (
                    <p className="text-sm text-slate-400">
                      No GitHub issues captured yet.
                    </p>
                  ) : (
                    (repository.github_metadata?.recent_issues || []).map((iss) => (
                      <div
                        key={iss.number}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-2.5 text-xs"
                      >
                        <div className="min-w-0 space-y-1">
                          <p className="font-medium text-slate-100">
                            #{iss.number} {iss.title}
                          </p>
                          <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                            <span className="capitalize">{iss.state}</span>
                            {iss.author && <span>· {iss.author}</span>}
                            {iss.updated_at && (
                              <span>· {new Date(iss.updated_at).toLocaleString()}</span>
                            )}
                            {iss.comments_count > 0 && (
                              <span>· {iss.comments_count} comments</span>
                            )}
                            {(iss.labels || []).map((lbl) => (
                              <span
                                key={lbl}
                                className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300"
                              >
                                {lbl}
                              </span>
                            ))}
                          </div>
                        </div>
                        {iss.html_url && (
                          <a
                            href={iss.html_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-indigo-400 hover:text-indigo-300 font-medium shrink-0"
                          >
                            View issue ↗
                          </a>
                        )}
                      </div>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'branches' && (
                <div className="grid gap-4 md:grid-cols-2">
                  <div className="space-y-2">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                      Branches
                    </h3>
                    {(repository.github_metadata?.branches || []).length === 0 ? (
                      <p className="text-xs text-slate-500">No branches fetched yet.</p>
                    ) : (
                      (repository.github_metadata?.branches || []).map((b) => (
                        <div
                          key={b.name}
                          className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
                        >
                          <span className="font-mono text-slate-200">{b.name}</span>
                          <span className="font-mono text-[11px] text-slate-400">
                            {b.sha ? b.sha.slice(0, 10) : '—'}
                            {b.protected ? ' · protected' : ''}
                          </span>
                        </div>
                      ))
                    )}
                  </div>
                  <div className="space-y-2">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                      Releases
                    </h3>
                    {(repository.github_metadata?.releases || []).length === 0 ? (
                      <p className="text-xs text-slate-500">No releases found.</p>
                    ) : (
                      (repository.github_metadata?.releases || []).map((rel) => (
                        <div
                          key={rel.tag_name || rel.name}
                          className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
                        >
                          <div>
                            <p className="font-medium text-slate-200">{rel.name || rel.tag_name}</p>
                            <p className="text-[11px] text-slate-400">
                              {rel.tag_name}
                              {rel.published_at
                                ? ` · ${new Date(rel.published_at).toLocaleDateString()}`
                                : ''}
                            </p>
                          </div>
                          {rel.html_url && (
                            <a
                              href={rel.html_url}
                              target="_blank"
                              rel="noreferrer"
                              className="text-indigo-400 hover:text-indigo-300 font-medium"
                            >
                              View ↗
                            </a>
                          )}
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {activeTab === 'insights' && (
                <div className="space-y-6">
                  <div className="grid gap-4 md:grid-cols-2">
                    <div className="space-y-2">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                        Languages Breakdown
                      </h3>
                      {(repository.github_metadata?.languages || []).length === 0 ? (
                        <p className="text-xs text-slate-500">No language breakdown available.</p>
                      ) : (
                        <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3">
                          {(repository.github_metadata?.languages || []).map((lang) => (
                            <div key={lang.language} className="space-y-1 text-xs">
                              <div className="flex justify-between text-slate-200">
                                <span>{lang.language}</span>
                                <span className="font-mono text-slate-400">{lang.percentage}%</span>
                              </div>
                              <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                                <div
                                  className="h-full bg-indigo-500"
                                  style={{ width: `${Math.min(100, lang.percentage)}%` }}
                                />
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="space-y-2">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                        Top Contributors
                      </h3>
                      {(repository.github_metadata?.contributors || []).length === 0 ? (
                        <p className="text-xs text-slate-500">No contributors fetched yet.</p>
                      ) : (
                        <div className="space-y-1.5">
                          {(repository.github_metadata?.contributors || []).slice(0, 10).map((c) => (
                            <div
                              key={c.login}
                              className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
                            >
                              <a
                                href={c.html_url || '#'}
                                target="_blank"
                                rel="noreferrer"
                                className="font-medium text-indigo-300 hover:text-indigo-200"
                              >
                                {c.login}
                              </a>
                              <span className="font-mono text-[11px] text-slate-400">
                                {c.contributions} commits
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>

                  <div className="space-y-2">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                      Recent GitHub Actions CI Runs
                    </h3>
                    {(repository.github_metadata?.workflow_runs || []).length === 0 ? (
                      <p className="text-xs text-slate-500">No workflow runs recorded.</p>
                    ) : (
                      <div className="space-y-2">
                        {(repository.github_metadata?.workflow_runs || []).map((run) => (
                          <div
                            key={run.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-2.5 text-xs"
                          >
                            <div className="space-y-0.5">
                              <p className="font-medium text-slate-100">
                                {run.name} {run.display_title ? `— ${run.display_title}` : ''}
                              </p>
                              <p className="text-[11px] text-slate-400">
                                Branch: <span className="font-mono">{run.head_branch || '—'}</span> ·{' '}
                                <span
                                  className={
                                    run.conclusion === 'success'
                                      ? 'text-emerald-300'
                                      : run.conclusion === 'failure'
                                      ? 'text-rose-300'
                                      : 'text-amber-300'
                                  }
                                >
                                  {run.conclusion || run.status}
                                </span>
                                {run.updated_at ? ` · ${new Date(run.updated_at).toLocaleString()}` : ''}
                              </p>
                            </div>
                            {run.html_url && (
                              <a
                                href={run.html_url}
                                target="_blank"
                                rel="noreferrer"
                                className="text-indigo-400 hover:text-indigo-300 font-medium"
                              >
                                View run ↗
                              </a>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </section>

            {selectedFile && (
              <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="font-mono text-sm font-semibold text-white">
                    {selectedFile.file_path}
                  </h3>
                  <button
                    type="button"
                    onClick={() => setSelectedFile(null)}
                    className="text-xs text-slate-400 hover:text-white"
                  >
                    Close
                  </button>
                </div>
                {loadingContent ? (
                  <LoadingSpinner label="Reading stored content..." />
                ) : (
                  <div className="max-h-96 overflow-auto rounded-xl border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-200">
                    {selectedContent.split('\n').map((line, idx) => {
                      const lineNum = idx + 1;
                      const isHighlighted =
                        highlightStartLine > 0 &&
                        lineNum >= highlightStartLine &&
                        lineNum <= (highlightEndLine || highlightStartLine);
                      return (
                        <div
                          key={lineNum}
                          className={`flex gap-3 px-2 py-0.5 ${
                            isHighlighted
                              ? 'border-l-2 border-indigo-400 bg-indigo-500/20 text-white'
                              : ''
                          }`}
                        >
                          <span className="w-10 shrink-0 select-none text-right text-slate-500">
                            {lineNum}
                          </span>
                          <span className="whitespace-pre">{line}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            )}
          </div>
        )}
      </div>
    </AppLayout>
  );
}
