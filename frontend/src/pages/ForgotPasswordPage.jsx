import { useState } from 'react';
import { Link } from 'react-router-dom';
import { authApi } from '../api/authApi';
import { Alert } from '../components/common/Alert';
import { FormField } from '../components/common/FormField';
import { AuthLayout } from '../components/layout/AuthLayout';
import { extractApiError, validateForgotPasswordForm } from '../utils/validators';

export function ForgotPasswordPage() {
  const [email, setEmail] = useState('');
  const [fieldError, setFieldError] = useState('');
  const [formError, setFormError] = useState('');
  const [successMessage, setSuccessMessage] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    const errors = validateForgotPasswordForm({ email });
    if (errors.email) {
      setFieldError(errors.email);
      return;
    }

    setSubmitting(true);
    setFormError('');
    setSuccessMessage('');
    try {
      const data = await authApi.forgotPassword({ email: email.trim() });
      setSuccessMessage(
        data.detail ||
          'If an account with that email exists, a password reset link has been sent.'
      );
    } catch (error) {
      const parsed = extractApiError(error);
      setFieldError(parsed.fieldErrors.email || '');
      setFormError(parsed.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthLayout
      title="Forgot password"
      subtitle="Enter your email address to receive a password reset link."
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Alert variant="error">{formError}</Alert>
        <Alert variant="success">{successMessage}</Alert>

        <FormField
          id="email"
          label="Email address"
          type="email"
          value={email}
          onChange={(event) => {
            setEmail(event.target.value);
            setFieldError('');
            setFormError('');
          }}
          error={fieldError}
          placeholder="engineer@company.com"
          autoComplete="email"
          required
        />

        <button
          type="submit"
          disabled={submitting}
          className="w-full rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
        >
          {submitting ? 'Sending link...' : 'Send reset link'}
        </button>

        <p className="pt-2 text-center text-xs text-slate-400">
          Remembered your password?{' '}
          <Link
            to="/login"
            className="font-medium text-indigo-400 hover:text-indigo-300"
          >
            Back to sign in
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}
