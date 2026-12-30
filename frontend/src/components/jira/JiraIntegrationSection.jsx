import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { jiraApi } from '../../api/jiraApi';
import { extractApiError } from '../../utils/validators';
import { Alert } from '../common/Alert';

export function JiraIntegrationSection({ projectId, canEdit = false }) {
  const [sources, setSources] = useState([]);
  const [connections, setConnections] = useState([]);
  const [loading, setLoading] = useState(true);

  const [jiraUrl, setJiraUrl] = useState('');
  const [showAuth, setShowAuth] = useState(false);
  const [email, setEmail] = useState('');
  const [apiToken, setApiToken] = useState('');
  const [authType, setAuthType] = useState('auto');

  const [submitting, setSubmitting] = useState(false);
  const [busySourceId, setBusySourceId] = useState('');
  const [resyncingAll, setResyncingAll] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const loadJiraData = useCallback(async () => {
    setLoading(true);
    try {
      const data = await jiraApi.listProjectSources(projectId);
      setSources(data.sources || []);
      setConnections(data.connections || []);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    loadJiraData();
  }, [loadJiraData]);

  async function handleSyncSubmit(event) {
    event.preventDefault();
    const trimmed = jiraUrl.trim();
    if (!trimmed) {
      setError('Please enter a Jira issue URL, project URL, or issue key.');
      return;
    }

    setSubmitting(true);
    setError('');
    setSuccess('');
    try {
      const payload = {
        jira_url: trimmed,
        save_credentials: true,
      };
      if (email.trim()) payload.email = email.trim();
      if (apiToken.trim()) payload.api_token = apiToken.trim();
      if (authType) payload.auth_type = authType;

      const res = await jiraApi.syncProjectSource(projectId, payload);
      const count = res?.issues_synced?.length ?? res?.source?.issues_synced_count ?? 0;
      const graphNodes = res?.graph_summary?.entities_count;
      const graphEdges = res?.graph_summary?.relationships_count;
      const graphNote =
        graphNodes != null
          ? ` Knowledge Graph refreshed (${graphNodes} entities, ${graphEdges} relationships).`
          : '';
      setSuccess(
        `Synced ${count} Jira issue${count === 1 ? '' : 's'} into Qdrant.${graphNote}`
      );
      setJiraUrl('');
      setApiToken('');
      await loadJiraData();
    } catch (err) {
      setError(extractApiError(err).message);
      await loadJiraData().catch(() => null);
    } finally {
      setSubmitting(false);
    }
  }

  async function handleResyncAll() {
    if (sources.length === 0) return;
    setResyncingAll(true);
    setError('');
    setSuccess('');
    let totalIssues = 0;
    const failures = [];
    for (const src of sources) {
      setBusySourceId(src.id);
      try {
        const res = await jiraApi.resyncProjectSource(projectId, src.id);
        totalIssues += res?.issues_synced?.length ?? res?.source?.issues_synced_count ?? 0;
      } catch (err) {
        failures.push(
          `${src.issue_key || src.project_key || src.target_type}: ${extractApiError(err).message}`
        );
      }
    }
    setBusySourceId('');
    setResyncingAll(false);
    await loadJiraData();
    if (failures.length > 0) {
      setError(`Some Jira sources failed to re-sync: ${failures.join('; ')}`);
    }
    if (totalIssues > 0 || failures.length < sources.length) {
      setSuccess(
        `Re-synced ${sources.length - failures.length}/${sources.length} Jira source${sources.length === 1 ? '' : 's'} (${totalIssues} issue${totalIssues === 1 ? '' : 's'}) and refreshed Knowledge Graph.`
      );
    }
  }

  async function handleResync(sourceId) {
    setBusySourceId(sourceId);
    setError('');
    setSuccess('');
    try {
      const res = await jiraApi.resyncProjectSource(projectId, sourceId);
      const count = res?.issues_synced?.length ?? 0;
      setSuccess(`Re-synced ${count} Jira issue${count === 1 ? '' : 's'} and updated Knowledge Graph.`);
      await loadJiraData();
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setBusySourceId('');
    }
  }

  async function handleDeleteSource(sourceId) {
    setBusySourceId(sourceId);
    setError('');
    setSuccess('');
    try {
      await jiraApi.deleteProjectSource(projectId, sourceId);
      setSuccess('Disconnected Jira source and cleaned up indexed issue chunks.');
      await loadJiraData();
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setBusySourceId('');
    }
  }

  async function handleDeleteConnection(connectionId) {
    setError('');
    setSuccess('');
    try {
      await jiraApi.deleteConnection(connectionId);
      setSuccess('Removed saved Jira credentials.');
      await loadJiraData();
    } catch (err) {
      setError(extractApiError(err).message);
    }
  }

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">
            Jira Issues & Knowledge Graph Sync
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Paste a Jira issue link (e.g.{' '}
            <span className="font-mono text-slate-300">
              https://dhis2.atlassian.net/browse/DHIS2-22596
            </span>
            ) or project link to chunk Jira tickets, link them with GitHub PRs/code in the Knowledge Graph, and ask the AI Assistant which files to change.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {canEdit && sources.length > 0 && (
            <button
              type="button"
              onClick={handleResyncAll}
              disabled={resyncingAll || Boolean(busySourceId)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-indigo-500/50 hover:bg-slate-700 disabled:opacity-60 transition"
            >
              {resyncingAll ? 'Re-syncing All...' : 'Re-sync All'}
            </button>
          )}
          <Link
            to={`/projects/${projectId}/chat`}
            className="rounded-lg border border-indigo-500/40 bg-indigo-950/60 px-3 py-1.5 text-xs font-semibold text-indigo-200 hover:bg-indigo-900/60 transition"
          >
            Ask AI about Jira →
          </Link>
        </div>
      </div>

      <Alert variant="error">{error}</Alert>
      <Alert variant="success">{success}</Alert>

      {canEdit && (
        <form onSubmit={handleSyncSubmit} className="space-y-3">
          <div className="flex flex-col gap-3 sm:flex-row">
            <input
              type="text"
              value={jiraUrl}
              onChange={(e) => setJiraUrl(e.target.value)}
              placeholder="https://your-domain.atlassian.net/browse/PROJ-123"
              aria-label="Jira Issue or Project URL"
              className="flex-1 rounded-xl border border-slate-700 bg-slate-950/80 px-4 py-2.5 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={submitting}
              className="rounded-xl bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
            >
              {submitting ? 'Syncing Jira...' : 'Sync Jira Link'}
            </button>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <button
              type="button"
              onClick={() => setShowAuth((prev) => !prev)}
              className="font-medium text-indigo-400 hover:text-indigo-300"
            >
              {showAuth
                ? 'Hide Jira credentials'
                : '+ Private Jira credentials (Email + API Token or Server PAT)'}
            </button>
            <span className="text-slate-500">
              Public Jira instances work without credentials.
            </span>
          </div>

          {showAuth && (
            <div className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4 sm:grid-cols-3">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-300">
                  Auth Mode
                </label>
                <select
                  value={authType}
                  onChange={(e) => setAuthType(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white focus:border-indigo-500 focus:outline-none"
                >
                  <option value="auto">Auto (Basic or Bearer)</option>
                  <option value="basic">Jira Cloud (Email + API Token)</option>
                  <option value="bearer">Jira Server / DC (Bearer PAT)</option>
                  <option value="none">Public (No Auth)</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-300">
                  Atlassian Email (Jira Cloud)
                </label>
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@company.com"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-300">
                  API Token / PAT (stored encrypted)
                </label>
                <input
                  type="password"
                  value={apiToken}
                  onChange={(e) => setApiToken(e.target.value)}
                  placeholder="Paste Jira API token or PAT"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </div>
            </div>
          )}
        </form>
      )}

      {connections.length > 0 && (
        <div className="space-y-2">
          <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Saved Jira Credentials ({connections.length})
          </p>
          <div className="flex flex-wrap gap-2">
            {connections.map((conn) => (
              <div
                key={conn.id}
                className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-1.5 text-xs text-slate-300"
              >
                <span className="font-mono text-indigo-300">{conn.base_url}</span>
                {conn.user_email && <span className="text-slate-400">({conn.user_email})</span>}
                <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                  {conn.has_token ? 'Token encrypted' : conn.auth_type}
                </span>
                {canEdit && (
                  <button
                    type="button"
                    onClick={() => handleDeleteConnection(conn.id)}
                    className="ml-1 text-rose-400 hover:text-rose-300"
                    title="Remove saved credentials"
                  >
                    Remove
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {loading ? (
        <p className="text-xs text-slate-400">Loading connected Jira links...</p>
      ) : (
        <div className="space-y-4">
          {sources.length > 0 && (
            <div className="space-y-2">
              <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Connected Jira Links ({sources.length})
              </p>
              <div className="space-y-2">
                {sources.map((src) => (
                  <div
                    key={src.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/60 px-4 py-3 text-xs"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="rounded-md bg-indigo-500/15 px-2 py-0.5 font-mono font-semibold text-indigo-300">
                          {src.issue_key || src.project_key || src.target_type}
                        </span>
                        <span
                          className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${
                            src.connection_status === 'synced'
                              ? 'bg-emerald-500/15 text-emerald-300'
                              : src.connection_status === 'failed'
                                ? 'bg-rose-500/15 text-rose-300'
                                : 'bg-amber-500/15 text-amber-300'
                          }`}
                        >
                          {src.connection_status} · {src.issues_synced_count} issue
                          {src.issues_synced_count === 1 ? '' : 's'}
                        </span>
                        {src.last_synced_at && (
                          <span className="text-[11px] text-slate-400">
                            Last synced: {new Date(src.last_synced_at).toLocaleString()}
                          </span>
                        )}
                      </div>
                      <a
                        href={src.source_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="block truncate font-mono text-[11px] text-slate-400 hover:text-indigo-300"
                      >
                        {src.source_url} ↗
                      </a>
                      {src.last_error && (
                        <p className="text-[11px] text-rose-300">{src.last_error}</p>
                      )}
                    </div>

                    {canEdit && (
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => handleResync(src.id)}
                          disabled={busySourceId === src.id || resyncingAll}
                          className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500/50 disabled:opacity-50"
                        >
                          {busySourceId === src.id ? 'Re-syncing...' : 'Re-sync'}
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDeleteSource(src.id)}
                          disabled={busySourceId === src.id || resyncingAll}
                          className="rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-900/40 disabled:opacity-50"
                        >
                          Disconnect
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
