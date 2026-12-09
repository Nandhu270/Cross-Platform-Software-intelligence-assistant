import { useCallback, useEffect, useState } from 'react';
import { organizationApi } from '../../api/organizationApi';
import { useAuth } from '../../hooks/useAuth';
import { extractApiError, validateMemberInviteForm } from '../../utils/validators';
import { Alert } from '../common/Alert';
import { FormField } from '../common/FormField';
import { LoadingSpinner } from '../common/LoadingSpinner';

const ROLE_OPTIONS_FOR_OWNER = ['owner', 'admin', 'member', 'viewer'];
const ROLE_OPTIONS_FOR_ADMIN = ['member', 'viewer'];

export function MembershipPanel({ organization }) {
  const { user } = useAuth();
  const currentRole = organization?.current_user_role;
  const canManageMembers = currentRole === 'owner' || currentRole === 'admin';
  const assignableRoles =
    currentRole === 'owner' ? ROLE_OPTIONS_FOR_OWNER : ROLE_OPTIONS_FOR_ADMIN;

  const [memberships, setMemberships] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [actionMessage, setActionMessage] = useState('');

  const [inviteForm, setInviteForm] = useState({ email: '', role: 'member' });
  const [inviteFieldErrors, setInviteFieldErrors] = useState({});
  const [inviting, setInviting] = useState(false);

  const loadMembers = useCallback(async () => {
    if (!organization?.id) {
      return;
    }
    setLoading(true);
    setError('');
    try {
      const list = await organizationApi.listMembers(organization.id);
      setMemberships(list);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, [organization?.id]);

  useEffect(() => {
    loadMembers();
  }, [loadMembers]);

  async function handleInvite(event) {
    event.preventDefault();
    const errors = validateMemberInviteForm(inviteForm);
    if (Object.keys(errors).length > 0) {
      setInviteFieldErrors(errors);
      return;
    }

    setInviting(true);
    setError('');
    setActionMessage('');
    try {
      const created = await organizationApi.addMember(organization.id, {
        email: inviteForm.email.trim(),
        role: inviteForm.role,
      });
      setMemberships((prev) => [...prev, created]);
      setInviteForm({ email: '', role: 'member' });
      setActionMessage(`Added ${created.email} as ${created.role}.`);
    } catch (err) {
      const parsed = extractApiError(err);
      setInviteFieldErrors(parsed.fieldErrors);
      setError(parsed.message);
    } finally {
      setInviting(false);
    }
  }

  async function handleRoleChange(membershipId, newRole) {
    setError('');
    setActionMessage('');
    try {
      const updated = await organizationApi.updateMemberRole(
        organization.id,
        membershipId,
        newRole
      );
      setMemberships((prev) =>
        prev.map((m) => (m.id === membershipId ? updated : m))
      );
      setActionMessage(`Updated ${updated.email} to ${updated.role}.`);
    } catch (err) {
      setError(extractApiError(err).message);
    }
  }

  async function handleRemove(membership) {
    setError('');
    setActionMessage('');
    try {
      await organizationApi.removeMember(organization.id, membership.id);
      setMemberships((prev) => prev.filter((m) => m.id !== membership.id));
      setActionMessage(`Removed ${membership.email} from workspace.`);
    } catch (err) {
      setError(extractApiError(err).message);
    }
  }

  function canEditTarget(target) {
    if (currentRole === 'owner') {
      return true;
    }
    if (currentRole === 'admin') {
      return target.role !== 'owner' && target.role !== 'admin';
    }
    return false;
  }

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-white">Workspace Members</h2>
        <p className="mt-1 text-sm text-slate-400">
          Your role: <span className="font-medium text-indigo-300 capitalize">{currentRole}</span>
        </p>
      </div>

      <Alert variant="error">{error}</Alert>
      <Alert variant="success">{actionMessage}</Alert>

      {canManageMembers && (
        <form
          onSubmit={handleInvite}
          noValidate
          className="grid gap-3 rounded-xl border border-slate-800 bg-slate-950/50 p-4 sm:grid-cols-[1fr_160px_auto] sm:items-end"
        >
          <FormField
            id="member-email"
            label="Add existing user by email"
            type="email"
            value={inviteForm.email}
            onChange={(e) => {
              setInviteForm((prev) => ({ ...prev, email: e.target.value }));
              setInviteFieldErrors((prev) => ({ ...prev, email: '' }));
            }}
            error={inviteFieldErrors.email}
            placeholder="teammate@company.com"
            required
          />

          <div>
            <label
              htmlFor="member-role"
              className="mb-1.5 block text-sm font-medium text-slate-200"
            >
              Role
            </label>
            <select
              id="member-role"
              value={inviteForm.role}
              onChange={(e) =>
                setInviteForm((prev) => ({ ...prev, role: e.target.value }))
              }
              className="w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2.5 text-sm text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              {assignableRoles.map((roleOption) => (
                <option key={roleOption} value={roleOption}>
                  {roleOption}
                </option>
              ))}
            </select>
          </div>

          <button
            type="submit"
            disabled={inviting}
            className="rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
          >
            {inviting ? 'Adding...' : 'Add member'}
          </button>
        </form>
      )}

      {loading ? (
        <LoadingSpinner label="Loading members..." />
      ) : memberships.length === 0 ? (
        <p className="text-sm text-slate-400">No members found.</p>
      ) : (
        <div className="divide-y divide-slate-800 rounded-xl border border-slate-800">
          {memberships.map((member) => {
            const isSelf = member.user_id === user?.id;
            const editable = canEditTarget(member);

            return (
              <div
                key={member.id}
                className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div>
                  <div className="text-sm font-medium text-white">
                    {member.full_name} {isSelf ? '(You)' : ''}
                  </div>
                  <div className="text-xs text-slate-400">{member.email}</div>
                </div>

                <div className="flex items-center gap-3">
                  {editable && canManageMembers ? (
                    <select
                      aria-label={`Role for ${member.email}`}
                      value={member.role}
                      onChange={(e) => handleRoleChange(member.id, e.target.value)}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-100"
                    >
                      {assignableRoles.map((roleOption) => (
                        <option key={roleOption} value={roleOption}>
                          {roleOption}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs capitalize text-slate-200">
                      {member.role}
                    </span>
                  )}

                  {((editable && canManageMembers) || isSelf) && (
                    <button
                      type="button"
                      onClick={() => handleRemove(member)}
                      className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-900/50 transition"
                    >
                      {isSelf ? 'Leave' : 'Remove'}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
