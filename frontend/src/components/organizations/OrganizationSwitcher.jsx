import { Link } from 'react-router-dom';
import { useOrganization } from '../../hooks/useOrganization';

export function OrganizationSwitcher() {
  const { organizations, activeOrganization, isLoadingOrgs, switchOrganization } =
    useOrganization();

  if (isLoadingOrgs && organizations.length === 0) {
    return (
      <span className="text-xs text-slate-400">Loading workspaces...</span>
    );
  }

  if (organizations.length === 0) {
    return (
      <Link
        to="/organizations"
        className="rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-xs font-medium text-indigo-300 hover:bg-indigo-500/20 transition"
      >
        + Create workspace
      </Link>
    );
  }

  return (
    <div className="flex items-center gap-2">
      <label htmlFor="org-switcher" className="sr-only">
        Active organization
      </label>
      <select
        id="org-switcher"
        aria-label="Active organization"
        value={activeOrganization?.id || ''}
        onChange={(event) => switchOrganization(event.target.value)}
        className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-100 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
      >
        {organizations.map((org) => (
          <option key={org.id} value={org.id}>
            {org.name} ({org.current_user_role})
          </option>
        ))}
      </select>
    </div>
  );
}
