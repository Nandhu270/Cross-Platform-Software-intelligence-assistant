import { useEffect, useState } from 'react';
import { authApi } from '../api/authApi';
import { Alert } from '../components/common/Alert';
import { FormField } from '../components/common/FormField';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { useAuth } from '../hooks/useAuth';
import {
  extractApiError,
  validateChangePasswordForm,
  validateProfileForm,
} from '../utils/validators';

export function ProfilePage() {
  const { refreshProfile, updateProfile } = useAuth();

  const [loadingProfile, setLoadingProfile] = useState(true);
  const [loadError, setLoadError] = useState('');

  const [profileForm, setProfileForm] = useState({
    email: '',
    full_name: '',
    job_title: '',
    bio: '',
  });
  const [profileFieldErrors, setProfileFieldErrors] = useState({});
  const [profileError, setProfileError] = useState('');
  const [profileSuccess, setProfileSuccess] = useState('');
  const [savingProfile, setSavingProfile] = useState(false);

  const [passwordForm, setPasswordForm] = useState({
    current_password: '',
    new_password: '',
    new_password_confirm: '',
  });
  const [passwordFieldErrors, setPasswordFieldErrors] = useState({});
  const [passwordError, setPasswordError] = useState('');
  const [passwordSuccess, setPasswordSuccess] = useState('');
  const [savingPassword, setSavingPassword] = useState(false);

  useEffect(() => {
    let active = true;
    async function load() {
      setLoadingProfile(true);
      setLoadError('');
      try {
        const freshUser = await refreshProfile();
        if (active && freshUser) {
          setProfileForm({
            email: freshUser.email || '',
            full_name: freshUser.full_name || '',
            job_title: freshUser.job_title || '',
            bio: freshUser.bio || '',
          });
        }
      } catch (error) {
        if (active) {
          setLoadError(extractApiError(error).message);
        }
      } finally {
        if (active) {
          setLoadingProfile(false);
        }
      }
    }
    load();
    return () => {
      active = false;
    };
  }, [refreshProfile]);

  async function handleProfileSubmit(event) {
    event.preventDefault();
    const errors = validateProfileForm(profileForm);
    if (Object.keys(errors).length > 0) {
      setProfileFieldErrors(errors);
      return;
    }

    setSavingProfile(true);
    setProfileError('');
    setProfileSuccess('');
    try {
      const updated = await updateProfile({
        full_name: profileForm.full_name.trim(),
        job_title: profileForm.job_title.trim(),
        bio: profileForm.bio.trim(),
      });
      setProfileForm({
        email: updated.email || '',
        full_name: updated.full_name || '',
        job_title: updated.job_title || '',
        bio: updated.bio || '',
      });
      setProfileSuccess('Profile updated successfully.');
    } catch (error) {
      const parsed = extractApiError(error);
      setProfileFieldErrors(parsed.fieldErrors);
      setProfileError(parsed.message);
    } finally {
      setSavingProfile(false);
    }
  }

  async function handlePasswordSubmit(event) {
    event.preventDefault();
    const errors = validateChangePasswordForm(passwordForm);
    if (Object.keys(errors).length > 0) {
      setPasswordFieldErrors(errors);
      return;
    }

    setSavingPassword(true);
    setPasswordError('');
    setPasswordSuccess('');
    try {
      const data = await authApi.changePassword(passwordForm);
      setPasswordSuccess(data.detail || 'Password updated successfully.');
      setPasswordForm({
        current_password: '',
        new_password: '',
        new_password_confirm: '',
      });
    } catch (error) {
      const parsed = extractApiError(error);
      setPasswordFieldErrors(parsed.fieldErrors);
      setPasswordError(parsed.message);
    } finally {
      setSavingPassword(false);
    }
  }

  return (
    <AppLayout>
      <div className="space-y-8">
        <div>
          <h1 className="text-2xl font-semibold text-white">Profile & Security</h1>
          <p className="mt-1 text-sm text-slate-400">
            Update your personal details and manage your account password.
          </p>
        </div>

        {loadingProfile ? (
          <LoadingSpinner label="Loading profile..." />
        ) : loadError ? (
          <Alert variant="error">{loadError}</Alert>
        ) : (
          <div className="grid gap-8 lg:grid-cols-2">
            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
              <h2 className="text-lg font-medium text-white">User Profile</h2>
              <form onSubmit={handleProfileSubmit} noValidate className="mt-5 space-y-4">
                <Alert variant="error">{profileError}</Alert>
                <Alert variant="success">{profileSuccess}</Alert>

                <div>
                  <label className="mb-1.5 block text-sm font-medium text-slate-300">
                    Email address
                  </label>
                  <input
                    type="email"
                    value={profileForm.email}
                    disabled
                    className="w-full rounded-lg border border-slate-800 bg-slate-950/40 px-3.5 py-2.5 text-sm text-slate-400 cursor-not-allowed"
                  />
                </div>

                <FormField
                  id="full_name"
                  label="Full name"
                  value={profileForm.full_name}
                  onChange={(e) => {
                    setProfileForm((p) => ({ ...p, full_name: e.target.value }));
                    setProfileFieldErrors((p) => ({ ...p, full_name: '' }));
                  }}
                  error={profileFieldErrors.full_name}
                  required
                />

                <FormField
                  id="job_title"
                  label="Job title"
                  value={profileForm.job_title}
                  onChange={(e) =>
                    setProfileForm((p) => ({ ...p, job_title: e.target.value }))
                  }
                  error={profileFieldErrors.job_title}
                />

                <FormField
                  id="bio"
                  label="Bio"
                  value={profileForm.bio}
                  onChange={(e) =>
                    setProfileForm((p) => ({ ...p, bio: e.target.value }))
                  }
                  error={profileFieldErrors.bio}
                  multiline
                />

                <button
                  type="submit"
                  disabled={savingProfile}
                  className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
                >
                  {savingProfile ? 'Saving...' : 'Save profile'}
                </button>
              </form>
            </section>

            <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
              <h2 className="text-lg font-medium text-white">Change Password</h2>
              <form onSubmit={handlePasswordSubmit} noValidate className="mt-5 space-y-4">
                <Alert variant="error">{passwordError}</Alert>
                <Alert variant="success">{passwordSuccess}</Alert>

                <FormField
                  id="current_password"
                  label="Current password"
                  type="password"
                  value={passwordForm.current_password}
                  onChange={(e) => {
                    setPasswordForm((p) => ({
                      ...p,
                      current_password: e.target.value,
                    }));
                    setPasswordFieldErrors((p) => ({
                      ...p,
                      current_password: '',
                    }));
                  }}
                  error={passwordFieldErrors.current_password}
                  autoComplete="current-password"
                  required
                />

                <FormField
                  id="new_password"
                  label="New password"
                  type="password"
                  value={passwordForm.new_password}
                  onChange={(e) => {
                    setPasswordForm((p) => ({
                      ...p,
                      new_password: e.target.value,
                    }));
                    setPasswordFieldErrors((p) => ({ ...p, new_password: '' }));
                  }}
                  error={passwordFieldErrors.new_password}
                  autoComplete="new-password"
                  required
                />

                <FormField
                  id="new_password_confirm"
                  label="Confirm new password"
                  type="password"
                  value={passwordForm.new_password_confirm}
                  onChange={(e) => {
                    setPasswordForm((p) => ({
                      ...p,
                      new_password_confirm: e.target.value,
                    }));
                    setPasswordFieldErrors((p) => ({
                      ...p,
                      new_password_confirm: '',
                    }));
                  }}
                  error={passwordFieldErrors.new_password_confirm}
                  autoComplete="new-password"
                  required
                />

                <button
                  type="submit"
                  disabled={savingPassword}
                  className="rounded-lg bg-slate-800 border border-slate-700 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-700 disabled:opacity-60 transition"
                >
                  {savingPassword ? 'Updating...' : 'Update password'}
                </button>
              </form>
            </section>
          </div>
        )}
      </div>
    </AppLayout>
  );
}
