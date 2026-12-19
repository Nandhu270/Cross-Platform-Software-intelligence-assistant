import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ingestionApi } from '../api/ingestionApi';
import { projectApi } from '../api/projectApi';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { ConnectRepositoryForm } from '../components/repositories/ConnectRepositoryForm';
import { GitHubConnectionCard } from '../components/repositories/GitHubConnectionCard';
import { RepositoryList } from '../components/repositories/RepositoryList';
import { JiraIntegrationSection } from '../components/jira/JiraIntegrationSection';
import { extractApiError } from '../utils/validators';

export function ConnectRepositoryPage() {
  const { projectId } = useParams();

  const [project, setProject] = useState(null);
  const [repositories, setRepositories] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [syncingId, setSyncingId] = useState('');

  const loadData = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [projData, repoList] = await Promise.all([
        projectApi.get(projectId),
        ingestionApi.listProjectRepositories(projectId),
      ]);
      setProject(projData);
      setRepositories(repoList);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const hasActiveSync = repositories.some(
    (r) => r.connection_status === 'syncing' && r.is_job_active !== false
  );

  useEffect(() => {
    if (!hasActiveSync) {
      return undefined;
    }
    const timer = setInterval(async () => {
      try {
        const latest = await ingestionApi.listProjectRepositories(projectId);
        setRepositories(latest);
      } catch {
        // Ignore transient polling errors; next tick will retry.
      }
    }, 1500);
    return () => clearInterval(timer);
  }, [hasActiveSync, projectId]);

  const role = project?.current_user_role;
  const canIngest = role === 'owner' || role === 'admin' || role === 'member';

  async function handleConnect(repositoryUrl) {
    setSuccess('');
    setError('');
    try {
      const connected = await ingestionApi.connectRepository(
        projectId,
        repositoryUrl
      );
      setRepositories((prev) => {
        const filtered = prev.filter((r) => r.id !== connected.id);
        return [connected, ...filtered];
      });
      if (connected.connection_status === 'syncing') {
        setSuccess(
          `Started background sync for ${connected.repository_identifier}. Progress will update automatically.`
        );
      } else {
        setSuccess(
          `Processed and chunked ${connected.repository_identifier} (${connected.stored_files} files in memory).`
        );
      }
    } catch (err) {
      // Refresh repository list so failed sync status/last_error is visible immediately.
      const updated = await ingestionApi
        .listProjectRepositories(projectId)
        .catch(() => null);
      if (updated) {
        setRepositories(updated);
      }
      throw err;
    }
  }

  async function handleSync(repoId) {
    setSyncingId(repoId);
    setError('');
    setSuccess('');
    try {
      const synced = await ingestionApi.syncRepository(repoId);
      setRepositories((prev) =>
        prev.map((r) => (r.id === repoId ? synced : r))
      );
      if (synced.connection_status === 'syncing') {
        setSuccess(
          `Started background sync for ${synced.repository_identifier}.`
        );
      } else {
        setSuccess(
          `Synced and chunked ${synced.repository_identifier} (${synced.stored_files} files processed in memory).`
        );
      }
    } catch (err) {
      setError(extractApiError(err).message);
      const updated = await ingestionApi
        .listProjectRepositories(projectId)
        .catch(() => null);
      if (updated) {
        setRepositories(updated);
      }
    } finally {
      setSyncingId('');
    }
  }

  return (
    <AppLayout>
      <div className="space-y-8">
        <div>
          <Link
            to={`/projects/${projectId}`}
            className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
          >
            ← Back to project
          </Link>
          <h1 className="mt-2 text-2xl font-semibold text-white">
            Connect Repositories &amp; Jira
          </h1>
          <p className="mt-1 text-sm text-slate-400">
            {project
              ? `Ingest GitHub repositories and Jira issues into ${project.name} (${project.organization_name}) and build their cross-source Knowledge Graph.`
              : 'Connect GitHub repositories and Jira links to ingest source content.'}
          </p>
        </div>

        <Alert variant="error">{error}</Alert>
        <Alert variant="success">{success}</Alert>

        {loading ? (
          <LoadingSpinner label="Loading project repositories..." />
        ) : !project ? (
          <Alert variant="error">
            Project unavailable or you do not have access.
          </Alert>
        ) : (
          <div className="space-y-8">
            {canIngest ? (
              <>
                <GitHubConnectionCard />
                <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
                  <h2 className="text-lg font-semibold text-white">
                    Ingest GitHub Repository
                  </h2>
                  <ConnectRepositoryForm onConnect={handleConnect} />
                </section>
              </>
            ) : (
              <Alert variant="info">
                Your role is Viewer (read-only). Contact an Owner, Admin, or
                Member to connect or sync repositories.
              </Alert>
            )}

            <section className="space-y-4">
              <h2 className="text-lg font-semibold text-white">
                Connected Repositories ({repositories.length})
              </h2>
              <RepositoryList
                repositories={repositories}
                canSync={canIngest}
                syncingId={syncingId}
                onSync={handleSync}
              />
            </section>

            <JiraIntegrationSection projectId={projectId} canEdit={canIngest} />
          </div>
        )}
      </div>
    </AppLayout>
  );
}
