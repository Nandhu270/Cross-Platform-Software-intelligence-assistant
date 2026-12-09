import { useState } from 'react';
import { Alert } from '../common/Alert';
import { FormField } from '../common/FormField';
import { extractApiError, validateOrganizationForm } from '../../utils/validators';

export function OrganizationForm({
  initialValues = { name: '', slug: '' },
  submitLabel = 'Create organization',
  onSubmit,
}) {
  const [form, setForm] = useState({
    name: initialValues.name || '',
    slug: initialValues.slug || '',
  });
  const [fieldErrors, setFieldErrors] = useState({});
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    const errors = validateOrganizationForm(form);
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }

    setSubmitting(true);
    setFormError('');
    try {
      const payload = { name: form.name.trim() };
      if (form.slug.trim()) {
        payload.slug = form.slug.trim();
      }
      await onSubmit(payload);
      if (!initialValues.name) {
        setForm({ name: '', slug: '' });
      }
    } catch (error) {
      const parsed = extractApiError(error);
      setFieldErrors(parsed.fieldErrors);
      setFormError(parsed.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-4">
      <Alert variant="error">{formError}</Alert>

      <FormField
        id="org-name"
        label="Organization name"
        value={form.name}
        onChange={(e) => {
          setForm((prev) => ({ ...prev, name: e.target.value }));
          setFieldErrors((prev) => ({ ...prev, name: '' }));
        }}
        error={fieldErrors.name}
        placeholder="Acme Engineering"
        required
      />

      <FormField
        id="org-slug"
        label="Workspace slug (optional)"
        value={form.slug}
        onChange={(e) => {
          setForm((prev) => ({ ...prev, slug: e.target.value }));
          setFieldErrors((prev) => ({ ...prev, slug: '' }));
        }}
        error={fieldErrors.slug}
        placeholder="acme-engineering"
      />

      <button
        type="submit"
        disabled={submitting}
        className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
      >
        {submitting ? 'Saving...' : submitLabel}
      </button>
    </form>
  );
}
