import { StrictMode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { authApi } from '../api/authApi';
import { organizationApi } from '../api/organizationApi';
import { projectApi } from '../api/projectApi';
import {
  clearAccessToken,
  getAccessToken,
  httpClient,
  refreshClient,
  registerUnauthorizedHandler,
  setAccessToken,
} from '../api/httpClient';
import { AuthProvider } from '../context/AuthContext';
import { OrganizationProvider } from '../context/OrganizationContext';
import { AppRouter } from '../routes/AppRouter';

vi.mock('../api/authApi', () => ({
  authApi: {
    fetchCsrf: vi.fn(),
    register: vi.fn(),
    login: vi.fn(),
    refresh: vi.fn(),
    logout: vi.fn(),
    getMe: vi.fn(),
    updateMe: vi.fn(),
    changePassword: vi.fn(),
    forgotPassword: vi.fn(),
    resetPassword: vi.fn(),
  },
}));

vi.mock('../api/organizationApi', () => ({
  organizationApi: {
    list: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    get: vi.fn(),
    update: vi.fn(),
    archive: vi.fn(),
    listMembers: vi.fn().mockResolvedValue([]),
    addMember: vi.fn(),
    updateMemberRole: vi.fn(),
    removeMember: vi.fn(),
  },
}));

vi.mock('../api/projectApi', () => ({
  projectApi: {
    listByOrganization: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    get: vi.fn(),
    update: vi.fn(),
    archive: vi.fn(),
  },
}));

function renderApp(initialPath = '/login', { skipBootstrap = true } = {}) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider skipBootstrap={skipBootstrap}>
        <OrganizationProvider>
          <AppRouter />
        </OrganizationProvider>
      </AuthProvider>
    </MemoryRouter>
  );
}

describe('Phase 1 Frontend Authentication & Routing', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
    clearAccessToken();
    organizationApi.list.mockResolvedValue([]);
    projectApi.listByOrganization.mockResolvedValue([]);
  });

  it('validates login form inputs before calling API', async () => {
    const user = userEvent.setup();
    renderApp('/login');

    await user.type(screen.getByLabelText(/email address/i), 'invalid-email');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    expect(await screen.findByText(/enter a valid email address/i)).toBeInTheDocument();
    expect(screen.getByText(/password is required/i)).toBeInTheDocument();
    expect(authApi.login).not.toHaveBeenCalled();
  });

  it('validates registration form password mismatch and length', async () => {
    const user = userEvent.setup();
    renderApp('/register');

    await user.type(screen.getByLabelText(/full name/i), 'Ada Lovelace');
    await user.type(screen.getByLabelText(/email address/i), 'ada@example.com');
    await user.type(screen.getByLabelText(/^password/i), 'short');
    await user.type(screen.getByLabelText(/confirm password/i), 'different');
    await user.click(screen.getByRole('button', { name: /create account/i }));

    expect(
      await screen.findByText(/password must be at least 8 characters/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/passwords do not match/i)).toBeInTheDocument();
    expect(authApi.register).not.toHaveBeenCalled();
  });

  it('completes login flow and renders authenticated dashboard', async () => {
    const user = userEvent.setup();
    authApi.login.mockResolvedValue({
      user: {
        id: '111',
        email: 'grace@example.com',
        full_name: 'Grace Hopper',
        job_title: 'Compiler Architect',
      },
      access: 'fresh-access-token',
    });

    renderApp('/login');

    await user.type(screen.getByLabelText(/email address/i), 'grace@example.com');
    await user.type(screen.getByLabelText(/password/i), 'StrongPass!2026');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    await waitFor(() => {
      expect(authApi.login).toHaveBeenCalledWith({
        email: 'grace@example.com',
        password: 'StrongPass!2026',
      });
    });

    expect(await screen.findByText(/welcome, grace hopper/i)).toBeInTheDocument();
    expect(screen.getByText(/grace@example\.com/i)).toBeInTheDocument();
  });

  it('completes registration flow and navigates to dashboard', async () => {
    const user = userEvent.setup();
    authApi.register.mockResolvedValue({
      user: {
        id: '222',
        email: 'linus@example.com',
        full_name: 'Linus Engineer',
        job_title: 'Kernel Lead',
      },
      access: 'reg-access-token',
    });

    renderApp('/register');

    await user.type(screen.getByLabelText(/full name/i), 'Linus Engineer');
    await user.type(screen.getByLabelText(/email address/i), 'linus@example.com');
    await user.type(screen.getByLabelText(/role or title/i), 'Kernel Lead');
    await user.type(screen.getByLabelText(/^password/i), 'StrongPass!2026');
    await user.type(screen.getByLabelText(/confirm password/i), 'StrongPass!2026');
    await user.click(screen.getByRole('button', { name: /create account/i }));

    expect(await screen.findByText(/welcome, linus engineer/i)).toBeInTheDocument();
  });

  it('redirects unauthenticated users from protected routes to login', async () => {
    authApi.fetchCsrf.mockResolvedValue({ csrf_token: 'csrf-123' });
    authApi.refresh.mockRejectedValue(new Error('No valid session cookie'));

    renderApp('/dashboard', { skipBootstrap: false });

    expect(await screen.findByRole('heading', { name: /sign in/i })).toBeInTheDocument();
  });

  it('logs out an authenticated user and redirects to login', async () => {
    const user = userEvent.setup();
    authApi.fetchCsrf.mockResolvedValue({ csrf_token: 'csrf-123' });
    authApi.refresh.mockResolvedValue({
      user: {
        id: '333',
        email: 'ken@example.com',
        full_name: 'Ken Thompson',
      },
      access: 'initial-access-token',
    });
    authApi.logout.mockResolvedValue({ detail: 'Logged out successfully.' });

    renderApp('/dashboard', { skipBootstrap: false });

    expect(await screen.findByText(/welcome, ken thompson/i)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /sign out/i }));

    await waitFor(() => {
      expect(authApi.logout).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByRole('heading', { name: /sign in/i })).toBeInTheDocument();
  });

  it('refreshes an expired access token and retries the original request', async () => {
    setAccessToken('expired-access-token');

    const originalHttpAdapter = httpClient.defaults.adapter;
    const originalRefreshAdapter = refreshClient.defaults.adapter;

    httpClient.defaults.adapter = async (config) => {
      if (config.headers.Authorization === 'Bearer expired-access-token') {
        const error = new Error('Unauthorized');
        error.config = config;
        error.response = { status: 401, data: {} };
        throw error;
      }
      return {
        data: { user: { email: 'refreshed@example.com' } },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
      };
    };

    refreshClient.defaults.adapter = async (config) => ({
      data: { access: 'fresh-rotated-access-token', csrf_token: 'new-csrf' },
      status: 200,
      statusText: 'OK',
      headers: {},
      config,
    });

    try {
      const response = await httpClient.get('/auth/me/');
      expect(response.status).toBe(200);
      expect(response.data.user.email).toBe('refreshed@example.com');
      expect(getAccessToken()).toBe('fresh-rotated-access-token');
    } finally {
      httpClient.defaults.adapter = originalHttpAdapter;
      refreshClient.defaults.adapter = originalRefreshAdapter;
    }
  });

  it('clears access token and triggers unauthorized handler when refresh fails', async () => {
    setAccessToken('expired-access-token');
    const unauthorizedMock = vi.fn();
    registerUnauthorizedHandler(unauthorizedMock);

    const originalHttpAdapter = httpClient.defaults.adapter;
    const originalRefreshAdapter = refreshClient.defaults.adapter;

    httpClient.defaults.adapter = async (config) => {
      const error = new Error('Unauthorized');
      error.config = config;
      error.response = { status: 401, data: {} };
      throw error;
    };

    refreshClient.defaults.adapter = async (config) => {
      const error = new Error('Refresh expired');
      error.config = config;
      error.response = { status: 401, data: {} };
      throw error;
    };

    try {
      await expect(httpClient.get('/auth/me/')).rejects.toThrow();
      expect(getAccessToken()).toBeNull();
      expect(unauthorizedMock).toHaveBeenCalledTimes(1);
    } finally {
      httpClient.defaults.adapter = originalHttpAdapter;
      refreshClient.defaults.adapter = originalRefreshAdapter;
    }
  });

  it('deduplicates StrictMode double-mount bootstrap so page refresh calls refresh once', async () => {
    authApi.fetchCsrf.mockResolvedValue({ csrf_token: 'csrf-strict' });
    authApi.refresh.mockResolvedValue({
      user: {
        id: '444',
        email: 'strict@example.com',
        full_name: 'Strict User',
      },
      access: 'strict-access-token',
    });

    render(
      <StrictMode>
        <MemoryRouter initialEntries={['/dashboard']}>
          <AuthProvider skipBootstrap={false}>
            <OrganizationProvider>
              <AppRouter />
            </OrganizationProvider>
          </AuthProvider>
        </MemoryRouter>
      </StrictMode>
    );

    expect(await screen.findByText(/welcome, strict user/i)).toBeInTheDocument();
    expect(authApi.fetchCsrf).toHaveBeenCalledTimes(1);
    expect(authApi.refresh).toHaveBeenCalledTimes(1);
  });
});
