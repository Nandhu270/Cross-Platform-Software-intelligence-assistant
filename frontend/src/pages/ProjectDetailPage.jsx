import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ingestionApi } from '../api/ingestionApi';
import { projectApi } from '../api/projectApi';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { JiraIntegrationSection } from '../components/jira/JiraIntegrationSection';
import { AppLayout } from '../components/layout/AppLayout';
import { ProjectForm } from '../components/projects/ProjectForm';
import { RepositoryList } from '../components/repositories/RepositoryList';
import { useOrganization } from '../hooks/useOrganization';
import { extractApiError } from '../utils/validators';

export function ProjectDetailPage() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const { refreshOrganizations } = useOrganization();

  const [project, setProject] = useState(null);
  const [repositories, setRepositories] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');
  const [archiving, setArchiving] = useState(false);

  const loadProject = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [data, repoList] = await Promise.all([
        projectApi.get(projectId),
        ingestionApi.listProjectRepositories(projectId),
      ]);
      setProject(data);
      setRepositories(repoList);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    loadProject();
  }, [loadProject]);

  const role = project?.current_user_role;
  const canEdit = role === 'owner' || role === 'admin' || role === 'member';
  const canArchive = role === 'owner' || role === 'admin';

  async function handleUpdate(payload) {
    setSuccessMessage('');
    const updated = await projectApi.update(projectId, payload);
    setProject(updated);
    setSuccessMessage('Project updated successfully.');
  }

  async function handleArchive() {
    setArchiving(true);
    setError('');
    try {
      await projectApi.archive(projectId);
      await refreshOrganizations();
      navigate('/projects', { replace: true });
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setArchiving(false);
    }
  }

  return (
    <AppLayout>
      <div className="space-y-6">
        <div className="flex items-center justify-between">
          <Link
            to="/projects"
            className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
          >
            ← Back to projects
          </Link>
        </div>

        <Alert variant="error">{error}</Alert>
        <Alert variant="success">{successMessage}</Alert>

        {loading ? (
          <LoadingSpinner label="Loading project details..." />
        ) : !project ? (
          <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-6 text-sm text-slate-300">
            Project unavailable or you do not have permission to view it.
          </div>
        ) : (
          <div className="space-y-6">
            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <p className="text-xs font-medium uppercase tracking-wider text-indigo-400">
                    {project.organization_name}
                  </p>
                  <h1 className="mt-1 text-2xl font-semibold text-white">
                    {project.name}
                  </h1>
                  <p className="mt-2 text-sm text-slate-300">
                    {project.description || 'No description provided.'}
                  </p>
                </div>

                {canArchive && (
                  <button
                    type="button"
                    onClick={handleArchive}
                    disabled={archiving}
                    className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3.5 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-900/50 disabled:opacity-60 transition"
                  >
                    {archiving ? 'Archiving...' : 'Archive project'}
                  </button>
                )}
              </div>

              <div className="mt-5 flex flex-wrap gap-4 text-xs text-slate-400">
                <span>Role: {project.current_user_role}</span>
                <span>Created by: {project.created_by_email || 'Unknown'}</span>
              </div>
            </section>

            <section className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-lg font-semibold text-white">
                  Connected Repositories ({repositories.length})
                </h2>
                <div className="flex flex-wrap items-center gap-2">
                  <Link
                    to={`/projects/${project.id}/chat`}
                    className="rounded-lg border border-indigo-500/50 bg-indigo-950/60 px-3.5 py-2 text-xs font-semibold text-indigo-200 hover:bg-indigo-900/60 transition"
                  >
                    AI Assistant
                  </Link>
                  <Link
                    to={`/projects/${project.id}/repositories`}
                    className="rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-500 transition"
                  >
                    {canEdit ? 'Connect repository' : 'View repositories'}
                  </Link>
                </div>
              </div>
              <RepositoryList repositories={repositories} />
            </section>

            <JiraIntegrationSection projectId={project.id} canEdit={canEdit} />

            {canEdit && (
              <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
                <h2 className="text-lg font-semibold text-white">
                  Edit Project
                </h2>
                <ProjectForm
                  key={project.id}
                  initialValues={{
                    name: project.name,
                    description: project.description,
                  }}
                  submitLabel="Save changes"
                  onSubmit={handleUpdate}
                />
              </section>
            )}
          </div>
        )}
      </div>
    </AppLayout>
  );
}
