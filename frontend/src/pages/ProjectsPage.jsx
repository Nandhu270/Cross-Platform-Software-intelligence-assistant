import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { projectApi } from '../api/projectApi';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { ProjectForm } from '../components/projects/ProjectForm';
import { ProjectList } from '../components/projects/ProjectList';
import { useOrganization } from '../hooks/useOrganization';
import { extractApiError } from '../utils/validators';

export function ProjectsPage() {
  const { activeOrganization, activeRole, isLoadingOrgs, refreshOrganizations } =
    useOrganization();

  const [projects, setProjects] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');

  const canCreateProject =
    activeRole === 'owner' || activeRole === 'admin' || activeRole === 'member';

  const loadProjects = useCallback(async () => {
    if (!activeOrganization?.id) {
      setProjects([]);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const list = await projectApi.listByOrganization(activeOrganization.id);
      setProjects(list);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [activeOrganization?.id]);

  useEffect(() => {
    loadProjects();
  }, [loadProjects]);

  async function handleCreateProject(payload) {
    if (!activeOrganization?.id) {
      return;
    }
    setSuccessMessage('');
    const created = await projectApi.create(activeOrganization.id, payload);
    setProjects((prev) => [created, ...prev]);
    setSuccessMessage(`Project "${created.name}" created.`);
    refreshOrganizations();
  }

  return (
    <AppLayout>
      <div className="space-y-8">
        <div>
          <h1 className="text-2xl font-semibold text-white">Projects</h1>
          <p className="mt-1 text-sm text-slate-400">
            {activeOrganization
              ? `Scoped to ${activeOrganization.name} (${activeRole})`
              : 'Select or create an organization to manage projects.'}
          </p>
        </div>

        <Alert variant="error">{error}</Alert>
        <Alert variant="success">{successMessage}</Alert>

        {isLoadingOrgs ? (
          <LoadingSpinner label="Loading workspace..." />
        ) : !activeOrganization ? (
          <div className="rounded-2xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center">
            <p className="text-sm text-slate-300">
              No active organization selected.
            </p>
            <Link
              to="/organizations"
              className="mt-4 inline-flex rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 transition"
            >
              Go to organizations
            </Link>
          </div>
        ) : (
          <div className="space-y-8">
            {canCreateProject ? (
              <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
                <h2 className="text-lg font-semibold text-white">
                  Create Project
                </h2>
                <ProjectForm
                  submitLabel="Create project"
                  onSubmit={handleCreateProject}
                />
              </section>
            ) : (
              <Alert variant="info">
                Your role in {activeOrganization.name} is Viewer (read-only).
                Contact an Owner or Admin to create projects.
              </Alert>
            )}

            <section className="space-y-4">
              <h2 className="text-lg font-semibold text-white">
                Organization Projects
              </h2>
              {loading ? (
                <LoadingSpinner label="Loading projects..." />
              ) : (
                <ProjectList projects={projects} />
              )}
            </section>
          </div>
        )}
      </div>
    </AppLayout>
  );
}
