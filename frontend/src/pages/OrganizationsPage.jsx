import { useState } from 'react';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { MembershipPanel } from '../components/organizations/MembershipPanel';
import { OrganizationForm } from '../components/organizations/OrganizationForm';
import { useOrganization } from '../hooks/useOrganization';
import { extractApiError } from '../utils/validators';

export function OrganizationsPage() {
  const {
    organizations,
    archivedOrganizations = [],
    activeOrganization,
    activeRole,
    isLoadingOrgs,
    orgError,
    switchOrganization,
    createOrganization,
    updateOrganization,
    archiveOrganization,
    unarchiveOrganization,
  } = useOrganization();

  const [statusMessage, setStatusMessage] = useState('');
  const [actionError, setActionError] = useState('');
  const [archiving, setArchiving] = useState(false);
  const [unarchivingOrgId, setUnarchivingOrgId] = useState(null);

  const canEditOrg = activeRole === 'owner' || activeRole === 'admin';
  const canArchiveOrg = activeRole === 'owner';

  async function handleCreate(payload) {
    setActionError('');
    const created = await createOrganization(payload);
    setStatusMessage(`Created organization "${created.name}" and switched to it.`);
  }

  async function handleUpdate(payload) {
    if (!activeOrganization) {
      return;
    }
    setActionError('');
    const updated = await updateOrganization(activeOrganization.id, payload);
    setStatusMessage(`Updated organization "${updated.name}".`);
  }

  async function handleArchive() {
    if (!activeOrganization) {
      return;
    }
    setArchiving(true);
    setActionError('');
    setStatusMessage('');
    try {
      const archivedName = activeOrganization.name;
      await archiveOrganization(activeOrganization.id);
      setStatusMessage(`Archived organization "${archivedName}".`);
    } catch (error) {
      setActionError(extractApiError(error).message);
    } finally {
      setArchiving(false);
    }
  }

  async function handleUnarchive(org) {
    if (!org || !unarchiveOrganization) {
      return;
    }
    setUnarchivingOrgId(org.id);
    setActionError('');
    setStatusMessage('');
    try {
      const restored = await unarchiveOrganization(org.id);
      setStatusMessage(`Unarchived organization "${restored.name}".`);
    } catch (error) {
      setActionError(extractApiError(error).message);
    } finally {
      setUnarchivingOrgId(null);
    }
  }

  return (
    <AppLayout>
      <div className="space-y-8">
        <div>
          <h1 className="text-2xl font-semibold text-white">Organizations</h1>
          <p className="mt-1 text-sm text-slate-400">
            Create workspaces, switch active tenants, and manage member roles.
          </p>
        </div>

        <Alert variant="error">{orgError || actionError}</Alert>
        <Alert variant="success">{statusMessage}</Alert>

        <div className="grid gap-8 lg:grid-cols-2">
          <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
            <h2 className="text-lg font-semibold text-white">
              Create Organization
            </h2>
            <OrganizationForm
              submitLabel="Create organization"
              onSubmit={handleCreate}
            />
          </section>

          <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
            <h2 className="text-lg font-semibold text-white">
              Your Organizations
            </h2>
            {isLoadingOrgs ? (
              <LoadingSpinner label="Loading organizations..." />
            ) : organizations.length === 0 ? (
              <p className="text-sm text-slate-400">
                You do not belong to any active organizations yet.
              </p>
            ) : (
              <div className="space-y-3">
                {organizations.map((org) => {
                  const isActive = org.id === activeOrganization?.id;
                  return (
                    <div
                      key={org.id}
                      className={`flex items-center justify-between rounded-xl border p-4 ${
                        isActive
                          ? 'border-indigo-500/60 bg-indigo-500/10'
                          : 'border-slate-800 bg-slate-950/50'
                      }`}
                    >
                      <div>
                        <div className="text-sm font-semibold text-white">
                          {org.name}
                        </div>
                        <div className="text-xs text-slate-400">
                          {org.slug} · Role:{' '}
                          <span className="capitalize">{org.current_user_role}</span>
                        </div>
                      </div>
                      {isActive ? (
                        <span className="rounded-full bg-indigo-500/20 px-2.5 py-0.5 text-xs font-medium text-indigo-300">
                          Active
                        </span>
                      ) : (
                        <button
                          type="button"
                          onClick={() => switchOrganization(org.id)}
                          className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700 transition"
                        >
                          Switch
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>

        {activeOrganization && (
          <div className="space-y-8">
            {canEditOrg && (
              <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h2 className="text-lg font-semibold text-white">
                      Organization Settings ({activeOrganization.name})
                    </h2>
                    <p className="text-xs text-slate-400">
                      Update workspace metadata or safely archive this organization.
                    </p>
                  </div>
                  {canArchiveOrg && (
                    <button
                      type="button"
                      onClick={handleArchive}
                      disabled={archiving}
                      className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3.5 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-900/50 disabled:opacity-60 transition"
                    >
                      {archiving ? 'Archiving...' : 'Archive organization'}
                    </button>
                  )}
                </div>

                <OrganizationForm
                  key={activeOrganization.id}
                  initialValues={{
                    name: activeOrganization.name,
                    slug: activeOrganization.slug,
                  }}
                  submitLabel="Save settings"
                  onSubmit={handleUpdate}
                />
              </section>
            )}

            <MembershipPanel organization={activeOrganization} />
          </div>
        )}

        <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
          <div>
            <h2 className="text-lg font-semibold text-white">
              Archived Organizations ({archivedOrganizations.length})
            </h2>
            <p className="text-xs text-slate-400">
              Restore archived organizations back to active workspaces (Owner only).
            </p>
          </div>
          {archivedOrganizations.length === 0 ? (
            <p className="text-sm text-slate-400">No archived organizations.</p>
          ) : (
            <div className="space-y-3">
              {archivedOrganizations.map((org) => {
                const isOwner = org.current_user_role === 'owner';
                return (
                  <div
                    key={org.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-950/50 p-4"
                  >
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-semibold text-slate-200">
                          {org.name}
                        </span>
                        <span className="rounded-full border border-amber-500/40 bg-amber-950/40 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                          Archived
                        </span>
                      </div>
                      <div className="text-xs text-slate-400">
                        {org.slug} · Role:{' '}
                        <span className="capitalize">{org.current_user_role}</span>
                      </div>
                    </div>
                    {isOwner ? (
                      <button
                        type="button"
                        onClick={() => handleUnarchive(org)}
                        disabled={unarchivingOrgId === org.id}
                        className="rounded-lg border border-emerald-500/40 bg-emerald-950/40 px-3 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-900/50 disabled:opacity-60 transition"
                      >
                        {unarchivingOrgId === org.id ? 'Unarchiving...' : 'Unarchive'}
                      </button>
                    ) : (
                      <span className="text-xs text-slate-500">
                        Owner role required to unarchive
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </AppLayout>
  );
}
