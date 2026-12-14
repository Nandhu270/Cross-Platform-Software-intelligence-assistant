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
  const [archivedProjects, setArchivedProjects] = useState([]);
  const [loading, setLoading] = useState(false);
  const [unarchivingProjectId, setUnarchivingProjectId] = useState(null);
  const [error, setError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');

  const canCreateProject =
    activeRole === 'owner' || activeRole === 'admin' || activeRole === 'member';
  const canUnarchiveProject = activeRole === 'owner' || activeRole === 'admin';

  const loadProjects = useCallback(async () => {
    if (!activeOrganization?.id) {
      setProjects([]);
      setArchivedProjects([]);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const [activeList, archivedList] = await Promise.all([
        projectApi.listByOrganization(activeOrganization.id),
        typeof projectApi.listArchivedByOrganization === 'function'
          ? projectApi.listArchivedByOrganization(activeOrganization.id).catch(() => [])
          : Promise.resolve([]),
      ]);
      setProjects(activeList);
      setArchivedProjects(archivedList || []);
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

  async function handleUnarchiveProject(proj) {
    if (!proj || typeof projectApi.unarchive !== 'function') {
      return;
    }
    setUnarchivingProjectId(proj.id);
    setError('');
    setSuccessMessage('');
    try {
      const restored = await projectApi.unarchive(proj.id);
      setArchivedProjects((prev) => prev.filter((item) => item.id !== proj.id));
      setProjects((prev) => [restored, ...prev.filter((item) => item.id !== proj.id)]);
      setSuccessMessage(`Project "${restored.name}" unarchived.`);
      refreshOrganizations();
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setUnarchivingProjectId(null);
    }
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

            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
              <div>
                <h2 className="text-lg font-semibold text-white">
                  Archived Projects ({archivedProjects.length})
                </h2>
                <p className="text-xs text-slate-400">
                  Restore archived projects inside {activeOrganization.name} (Admin or Owner).
                </p>
              </div>
              {archivedProjects.length === 0 ? (
                <p className="text-sm text-slate-400">
                  No archived projects in this organization.
                </p>
              ) : (
                <div className="space-y-3">
                  {archivedProjects.map((proj) => (
                    <div
                      key={proj.id}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/50 p-4"
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-semibold text-slate-200">
                            {proj.name}
                          </span>
                          <span className="rounded-full border border-amber-500/40 bg-amber-950/40 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                            Archived
                          </span>
                        </div>
                        <p className="mt-1 text-xs text-slate-400">
                          {proj.description || 'No description provided.'}
                        </p>
                      </div>
                      {canUnarchiveProject ? (
                        <button
                          type="button"
                          onClick={() => handleUnarchiveProject(proj)}
                          disabled={unarchivingProjectId === proj.id}
                          className="rounded-lg border border-emerald-500/40 bg-emerald-950/40 px-3 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-900/50 disabled:opacity-60 transition shrink-0"
                        >
                          {unarchivingProjectId === proj.id
                            ? 'Unarchiving...'
                            : 'Unarchive'}
                        </button>
                      ) : (
                        <span className="text-xs text-slate-500">
                          Admin or Owner required
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
        )}
      </div>
    </AppLayout>
  );
}
