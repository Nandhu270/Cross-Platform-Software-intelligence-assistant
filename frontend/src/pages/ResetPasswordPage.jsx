import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { authApi } from '../api/authApi';
import { Alert } from '../components/common/Alert';
import { FormField } from '../components/common/FormField';
import { AuthLayout } from '../components/layout/AuthLayout';
import { extractApiError, validateResetPasswordForm } from '../utils/validators';

export function ResetPasswordPage() {
  const [searchParams] = useSearchParams();
  const uid = searchParams.get('uid') || '';
  const token = searchParams.get('token') || '';

  const [form, setForm] = useState({
    new_password: '',
    new_password_confirm: '',
  });
  const [fieldErrors, setFieldErrors] = useState({});
  const [formError, setFormError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const missingTokenParams = !uid || !token;

  function handleChange(field) {
    return (event) => {
      setForm((prev) => ({ ...prev, [field]: event.target.value }));
      setFieldErrors((prev) => ({ ...prev, [field]: '' }));
      setFormError('');
    };
  }

  async function handleSubmit(event) {
    event.preventDefault();
    if (missingTokenParams) {
      setFormError('Password reset parameters are missing or invalid.');
      return;
    }

    const validationErrors = validateResetPasswordForm(form);
    if (Object.keys(validationErrors).length > 0) {
      setFieldErrors(validationErrors);
      return;
    }

    setSubmitting(true);
    setFormError('');
    setSuccessMessage('');
    try {
      const data = await authApi.resetPassword({
        uid,
        token,
        new_password: form.new_password,
        new_password_confirm: form.new_password_confirm,
      });
      setSuccessMessage(data.detail || 'Password has been reset successfully.');
      setForm({ new_password: '', new_password_confirm: '' });
    } catch (error) {
      const parsed = extractApiError(error);
      setFieldErrors(parsed.fieldErrors);
      setFormError(parsed.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayout
      title="Reset password"
      subtitle="Choose a strong new password for your account."
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        {missingTokenParams && (
          <Alert variant="error">
            Invalid reset link. Request a new password reset link to continue.
          </Alert>
        )}
        <Alert variant="error">{formError}</Alert>
        <Alert variant="success">{successMessage}</Alert>

        <FormField
          id="new_password"
          label="New password"
          type="password"
          value={form.new_password}
          onChange={handleChange('new_password')}
          error={fieldErrors.new_password}
          placeholder="At least 8 characters"
          autoComplete="new-password"
          required
        />

        <FormField
          id="new_password_confirm"
          label="Confirm new password"
          type="password"
          value={form.new_password_confirm}
          onChange={handleChange('new_password_confirm')}
          error={fieldErrors.new_password_confirm}
          placeholder="Re-enter your new password"
          autoComplete="new-password"
          required
        />

        <button
          type="submit"
          disabled={submitting || missingTokenParams}
          className="w-full rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
        >
          {submitting ? 'Resetting password...' : 'Reset password'}
        </button>

        <p className="pt-2 text-center text-xs text-slate-400">
          <Link
            to="/login"
            className="font-medium text-indigo-400 hover:text-indigo-300"
          >
            Return to sign in
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}
