import { useState } from 'react';
import { extractApiError, validateProjectForm } from '../../utils/validators';
import { Alert } from '../common/Alert';
import { FormField } from '../common/FormField';

export function ProjectForm({
  initialValues = { name: '', description: '' },
  submitLabel = 'Create project',
  onSubmit,
}) {
  const [form, setForm] = useState({
    name: initialValues.name || '',
    description: initialValues.description || '',
  });
  const [fieldErrors, setFieldErrors] = useState({});
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    const errors = validateProjectForm(form);
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }

    setSubmitting(true);
    setFormError('');
    try {
      await onSubmit({
        name: form.name.trim(),
        description: form.description.trim(),
      });
      if (!initialValues.name) {
        setForm({ name: '', description: '' });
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
        id="project-name"
        label="Project name"
        value={form.name}
        onChange={(e) => {
          setForm((prev) => ({ ...prev, name: e.target.value }));
          setFieldErrors((prev) => ({ ...prev, name: '' }));
        }}
        error={fieldErrors.name}
        placeholder="Core Search Service"
        required
      />

      <FormField
        id="project-description"
        label="Description"
        value={form.description}
        onChange={(e) =>
          setForm((prev) => ({ ...prev, description: e.target.value }))
        }
        error={fieldErrors.description}
        placeholder="Repository intelligence scope and notes"
        multiline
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
