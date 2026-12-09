import { Link } from 'react-router-dom';

export function ProjectList({ projects }) {
  if (!projects || projects.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center">
        <p className="text-sm font-medium text-slate-200">
          No projects in this organization yet.
        </p>
        <p className="mt-1 text-xs text-slate-400">
          Authorized members can create a project to organize repositories and
          documentation.
        </p>
      </div>
    );
  }

  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
      {projects.map((project) => (
        <Link
          key={project.id}
          to={`/projects/${project.id}`}
          className="group rounded-2xl border border-slate-800 bg-slate-900/70 p-5 hover:border-indigo-500/50 transition"
        >
          <div className="flex items-start justify-between gap-2">
            <h3 className="text-base font-semibold text-white group-hover:text-indigo-300 transition">
              {project.name}
            </h3>
            <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] capitalize text-slate-300">
              {project.current_user_role}
            </span>
          </div>
          <p className="mt-2 line-clamp-2 text-xs text-slate-400">
            {project.description || 'No description provided.'}
          </p>
          <div className="mt-4 text-[11px] text-slate-500">
            Created by {project.created_by_email || 'Unknown'}
          </div>
        </Link>
      ))}
    </div>
  );
}
