import { useCallback, useEffect, useState } from 'react';
import { ingestionApi } from '../../api/ingestionApi';
import { extractApiError } from '../../utils/validators';
import { Alert } from '../common/Alert';
import { FormField } from '../common/FormField';

export function GitHubConnectionCard() {
  const [connection, setConnection] = useState(null);
  const [token, setToken] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');

  const loadStatus = useCallback(async () => {
    setLoading(true);
    try {
      const status = await ingestionApi.getGitHubConnection();
      setConnection(status);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadStatus();
  }, [loadStatus]);

  async function handleConnectToken(event) {
    event.preventDefault();
    if (!token.trim()) {
      setError('Enter a GitHub personal access token.');
      return;
    }
    setSaving(true);
    setError('');
    setSuccess('');
    try {
      const updated = await ingestionApi.connectGitHubToken(token.trim());
      setConnection(updated);
      setToken('');
      setSuccess(
        `Connected GitHub account${updated.provider_username ? ` (${updated.provider_username})` : ''}.`
      );
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleDisconnect() {
    setSaving(true);
    setError('');
    setSuccess('');
    try {
      await ingestionApi.disconnectGitHub();
      setConnection((prev) => ({
        ...prev,
        connected: false,
        provider_username: '',
      }));
      setSuccess('Disconnected GitHub credentials.');
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleOAuthStart() {
    setError('');
    try {
      const authorizeUrl = await ingestionApi.getGitHubOAuthAuthorizeUrl();
      window.location.assign(authorizeUrl);
    } catch (err) {
      setError(extractApiError(err).message);
    }
  }

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">
            GitHub Authorization (Private Repositories)
          </h2>
          <p className="mt-1 text-xs text-slate-400">
            Public GitHub repositories work without authorization. Connect your
            own GitHub token or OAuth account for private repositories.
          </p>
        </div>

        {!loading && (
          <span
            className={`rounded-full border px-3 py-1 text-xs font-medium ${
              connection?.connected
                ? 'border-emerald-500/40 bg-emerald-950/50 text-emerald-300'
                : 'border-slate-700 bg-slate-800 text-slate-300'
            }`}
          >
            {connection?.connected
              ? `Connected: ${connection.provider_username || 'GitHub User'}`
              : 'Public access only'}
          </span>
        )}
      </div>

      <Alert variant="error">{error}</Alert>
      <Alert variant="success">{success}</Alert>

      {connection?.connected ? (
        <div className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-950/50 p-4">
          <p className="text-xs text-slate-300">
            Your encrypted GitHub token is active for private repositories you
            connect or sync.
          </p>
          <button
            type="button"
            onClick={handleDisconnect}
            disabled={saving}
            className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-900/50 disabled:opacity-60 transition"
          >
            Disconnect
          </button>
        </div>
      ) : (
        <form onSubmit={handleConnectToken} noValidate className="space-y-3">
          <FormField
            id="github-access-token"
            label="Personal access token (optional for public repos)"
            type="password"
            value={token}
            onChange={(e) => {
              setToken(e.target.value);
              setError('');
            }}
            placeholder="ghp_... or github_pat_..."
          />

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              disabled={saving}
              className="rounded-lg bg-slate-800 border border-slate-700 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-700 disabled:opacity-60 transition"
            >
              {saving ? 'Verifying token...' : 'Save GitHub token'}
            </button>

            {connection?.oauth_configured && (
              <button
                type="button"
                onClick={handleOAuthStart}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500 transition"
              >
                Authorize via GitHub OAuth
              </button>
            )}
          </div>
        </form>
      )}
    </section>
  );
}
