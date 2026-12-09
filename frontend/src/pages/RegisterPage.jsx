import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Alert } from '../components/common/Alert';
import { FormField } from '../components/common/FormField';
import { AuthLayout } from '../components/layout/AuthLayout';
import { useAuth } from '../hooks/useAuth';
import { extractApiError, validateRegisterForm } from '../utils/validators';

export function RegisterPage() {
  const { register } = useAuth();
  const navigate = useNavigate();

  const [form, setForm] = useState({
    full_name: '',
    email: '',
    job_title: '',
    password: '',
    password_confirm: '',
  });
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
    const validationErrors = validateRegisterForm(form);
    if (Object.keys(validationErrors).length > 0) {
      setFieldErrors(validationErrors);
      return;
    }

    setSubmitting(true);
    setFormError('');
    try {
      await register({
        full_name: form.full_name.trim(),
        email: form.email.trim(),
        job_title: form.job_title.trim(),
        password: form.password,
        password_confirm: form.password_confirm,
      });
      navigate('/dashboard', { replace: true });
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
      title="Create account"
      subtitle="Register with your email to access the platform."
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Alert variant="error">{formError}</Alert>

        <FormField
          id="full_name"
          label="Full name"
          value={form.full_name}
          onChange={handleChange('full_name')}
          error={fieldErrors.full_name}
          placeholder="Ada Lovelace"
          autoComplete="name"
          required
        />

        <FormField
          id="email"
          label="Email address"
          type="email"
          value={form.email}
          onChange={handleChange('email')}
          error={fieldErrors.email}
          placeholder="ada@company.com"
          autoComplete="email"
          required
        />

        <FormField
          id="job_title"
          label="Role or title (optional)"
          value={form.job_title}
          onChange={handleChange('job_title')}
          error={fieldErrors.job_title}
          placeholder="Senior Software Engineer"
          autoComplete="organization-title"
        />

        <FormField
          id="password"
          label="Password"
          type="password"
          value={form.password}
          onChange={handleChange('password')}
          error={fieldErrors.password}
          placeholder="At least 8 characters"
          autoComplete="new-password"
          required
        />

        <FormField
          id="password_confirm"
          label="Confirm password"
          type="password"
          value={form.password_confirm}
          onChange={handleChange('password_confirm')}
          error={fieldErrors.password_confirm}
          placeholder="Re-enter your password"
          autoComplete="new-password"
          required
        />

        <button
          type="submit"
          disabled={submitting}
          className="w-full rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
        >
          {submitting ? 'Creating account...' : 'Create account'}
        </button>

        <p className="pt-2 text-center text-xs text-slate-400">
          Already have an account?{' '}
          <Link
            to="/login"
            className="font-medium text-indigo-400 hover:text-indigo-300"
          >
            Sign in
          </Link>
        </p>
      </form>
    </AuthLayout>
  );
}
