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
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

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
      const [refreshedFiles, vectorStats] = await Promise.all([
        ingestionApi.listRepositoryFiles(repoId),
        knowledgeBaseApi.getRepositoryIndexStatus(repoId).catch(() => null),
      ]);
      setFiles(refreshedFiles);
      setIndexStatus(vectorStats);
      setSuccess(`Synchronized, chunked, and updated ${updated.repository_identifier}.`);
    } catch (err) {
      setError(extractApiError(err).message);
      const latestRepo = await ingestionApi.getRepository(repoId).catch(() => null);
      if (latestRepo) {
        setRepository(latestRepo);
      }
    } finally {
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
      setSuccess(
        `Indexed ${res.indexed_count} chunks to Qdrant (${res.skipped_count} unchanged skipped).`
      );
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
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
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium capitalize text-slate-200">
                    Status: {repository.connection_status}
                  </span>
                  {indexStatus && (
                    <span className="rounded-full border border-emerald-500/40 bg-emerald-950/50 px-3 py-1 text-xs font-medium text-emerald-200">
                      VectorDB: {indexStatus.indexed_count} indexed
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
                        disabled={indexing || syncing}
                        className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-1.5 text-xs font-semibold text-slate-100 hover:bg-slate-700 disabled:opacity-60 transition"
                      >
                        {indexing ? 'Indexing...' : 'Re-index VectorDB'}
                      </button>
                      <button
                        type="button"
                        onClick={handleSync}
                        disabled={syncing || indexing}
                        className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
                      >
                        {syncing ? 'Syncing...' : 'Re-sync'}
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
                  <p className="text-[11px] text-slate-400">Ignored Paths</p>
                  <p className="mt-1 text-sm font-semibold text-slate-200">
                    {repository.ignored_files_count}
                  </p>
                </div>
              </div>
            </section>

            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-lg font-semibold text-white">
                  Ingested Files ({files.length})
                </h2>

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
              </div>

              {files.length === 0 ? (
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
