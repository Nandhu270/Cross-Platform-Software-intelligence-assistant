import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { projectApi } from '../api/projectApi';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { ProjectList } from '../components/projects/ProjectList';
import { useAuth } from '../hooks/useAuth';
import { useOrganization } from '../hooks/useOrganization';
import { extractApiError } from '../utils/validators';

export function DashboardPage() {
  const { user } = useAuth();
  const { activeOrganization, activeRole, isLoadingOrgs, orgError } =
    useOrganization();

  const [projects, setProjects] = useState([]);
  const [loadingProjects, setLoadingProjects] = useState(false);
  const [projectsError, setProjectsError] = useState('');

  useEffect(() => {
    if (!activeOrganization?.id) {
      setProjects([]);
      return;
    }

    let cancelled = false;
    async function load() {
      setLoadingProjects(true);
      setProjectsError('');
      try {
        const list = await projectApi.listByOrganization(activeOrganization.id);
        if (!cancelled) {
          setProjects(list);
        }
      } catch (error) {
        if (!cancelled) {
          setProjectsError(extractApiError(error).message);
        }
      } finally {
        if (!cancelled) {
          setLoadingProjects(false);
        }
      }
    }
    load();
    return () => {
      cancelled = true;
    };
  }, [activeOrganization?.id]);

  return (
    <AppLayout>
      <div className="space-y-6">
        <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
          <p className="text-xs font-medium uppercase tracking-wider text-indigo-400">
            Authenticated Workspace
          </p>
          <h1 className="mt-2 text-2xl font-semibold text-white">
            Welcome, {user?.full_name || user?.email}
          </h1>
          <p className="mt-2 text-sm text-slate-300">
            Signed in as <span className="font-medium text-slate-100">{user?.email}</span>
            {user?.job_title ? ` · ${user.job_title}` : ''}
          </p>
        </section>

        <Alert variant="error">{orgError}</Alert>

        {isLoadingOrgs ? (
          <LoadingSpinner label="Loading organizations..." />
        ) : !activeOrganization ? (
          <section className="rounded-2xl border border-dashed border-slate-800 bg-slate-900/50 p-8 text-center">
            <h2 className="text-lg font-semibold text-white">
              No organizations yet
            </h2>
            <p className="mt-1.5 text-sm text-slate-400">
              Create your first organization workspace to organize projects and
              invite team members.
            </p>
            <div className="mt-5">
              <Link
                to="/organizations"
                className="inline-flex items-center rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 transition"
              >
                Create organization
              </Link>
            </div>
          </section>
        ) : (
          <>
            <section className="grid gap-4 sm:grid-cols-3">
              <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                <p className="text-xs text-slate-400">Active Organization</p>
                <p className="mt-1 text-lg font-semibold text-white">
                  {activeOrganization.name}
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  Slug: {activeOrganization.slug}
                </p>
              </div>
              <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                <p className="text-xs text-slate-400">Your Role</p>
                <p className="mt-1 text-lg font-semibold capitalize text-indigo-300">
                  {activeRole}
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  {activeOrganization.member_count} member(s)
                </p>
              </div>
              <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                <p className="text-xs text-slate-400">Active Projects</p>
                <p className="mt-1 text-lg font-semibold text-white">
                  {projects.length}
                </p>
                <Link
                  to="/projects"
                  className="mt-1 inline-block text-xs font-medium text-indigo-400 hover:text-indigo-300"
                >
                  Open projects →
                </Link>
              </div>
            </section>

            <section className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white">
                  Projects in {activeOrganization.name}
                </h2>
                <Link
                  to="/projects"
                  className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
                >
                  View all projects
                </Link>
              </div>
              <Alert variant="error">{projectsError}</Alert>
              {loadingProjects ? (
                <LoadingSpinner label="Loading projects..." />
              ) : (
                <ProjectList projects={projects} />
              )}
            </section>
          </>
        )}
      </div>
    </AppLayout>
  );
}
