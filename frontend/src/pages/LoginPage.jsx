import { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Alert } from '../components/common/Alert';
import { FormField } from '../components/common/FormField';
import { AuthLayout } from '../components/layout/AuthLayout';
import { useAuth } from '../hooks/useAuth';
import { extractApiError, validateLoginForm } from '../utils/validators';

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const redirectTarget = location.state?.from?.pathname || '/dashboard';

  const [form, setForm] = useState({ email: '', password: '' });
  const [fieldErrors, setFieldErrors] = useState({});
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  function handleChange(field) {
    return (event) => {
      setForm((prev) => ({ ...prev, [field]: event.target.value }));
      setFieldErrors((prev) => ({ ...prev, [field]: '' }));
      setFormError('');
    };
  }

  async function handleSubmit(event) {
    event.preventDefault();
    const validationErrors = validateLoginForm(form);
    if (Object.keys(validationErrors).length > 0) {
      setFieldErrors(validationErrors);
      return;
    }

    setSubmitting(true);
    setFormError('');
    try {
      await login({
        email: form.email.trim(),
        password: form.password,
      });
      navigate(redirectTarget, { replace: true });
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
      title="Sign in"
      subtitle="Access your software intelligence workspace."
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Alert variant="error">{formError}</Alert>

        <FormField
          id="email"
          label="Email address"
          type="email"
          value={form.email}
          onChange={handleChange('email')}
          error={fieldErrors.email}
          placeholder="engineer@company.com"
          autoComplete="email"
          required
        />

        <FormField
          id="password"
          label="Password"
          type="password"
          value={form.password}
          onChange={handleChange('password')}
          error={fieldErrors.password}
          placeholder="Enter your password"
          autoComplete="current-password"
          required
        />

        <div className="flex items-center justify-end">
          <Link
            to="/forgot-password"
            className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
          >
            Forgot password?
          </Link>
        </div>

        <button
          type="submit"
          disabled={submitting}
          className="w-full rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
        >
          {submitting ? 'Signing in...' : 'Sign in'}
        </button>

        <p className="pt-2 text-center text-xs text-slate-400">
          Need an account?{' '}
          <Link
            to="/register"
            className="font-medium text-indigo-400 hover:text-indigo-300"
          >
            Create account
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}
