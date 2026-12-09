import { useState } from 'react';
import { extractApiError, validateRepositoryUrlForm } from '../../utils/validators';
import { Alert } from '../common/Alert';
import { FormField } from '../common/FormField';

export function ConnectRepositoryForm({ onConnect }) {
  const [repositoryUrl, setRepositoryUrl] = useState('');
  const [fieldError, setFieldError] = useState('');
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    const errors = validateRepositoryUrlForm({ repository_url: repositoryUrl });
    if (errors.repository_url) {
      setFieldError(errors.repository_url);
      return;
    }

    setSubmitting(true);
    setFormError('');
    try {
      await onConnect(repositoryUrl.trim());
      setRepositoryUrl('');
    } catch (err) {
      const parsed = extractApiError(err);
      setFieldError(parsed.fieldErrors.repository_url || '');
      setFormError(parsed.message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-4">
      <Alert variant="error">{formError}</Alert>

      <FormField
        id="repository-url"
        label="GitHub repository URL"
        type="url"
        value={repositoryUrl}
        onChange={(e) => {
          setRepositoryUrl(e.target.value);
          setFieldError('');
          setFormError('');
        }}
        error={fieldError}
        placeholder="https://github.com/owner/repository"
        required
      />

      <button
        type="submit"
        disabled={submitting}
        className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition"
      >
        {submitting ? 'Connecting & ingesting...' : 'Connect repository'}
      </button>
    </form>
  );
}
