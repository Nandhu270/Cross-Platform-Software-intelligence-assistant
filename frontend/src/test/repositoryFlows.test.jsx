import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { authApi } from '../api/authApi';
import { ingestionApi } from '../api/ingestionApi';
import { knowledgeBaseApi } from '../api/knowledgeBaseApi';
import { organizationApi } from '../api/organizationApi';
import { projectApi } from '../api/projectApi';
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
    list: vi.fn(),
    create: vi.fn(),
    get: vi.fn(),
    update: vi.fn(),
    archive: vi.fn(),
    listMembers: vi.fn(),
    addMember: vi.fn(),
    updateMemberRole: vi.fn(),
    removeMember: vi.fn(),
  },
}));

vi.mock('../api/projectApi', () => ({
  projectApi: {
    listByOrganization: vi.fn(),
    create: vi.fn(),
    get: vi.fn(),
    update: vi.fn(),
    archive: vi.fn(),
  },
}));

vi.mock('../api/ingestionApi', () => ({
  ingestionApi: {
    getGitHubConnection: vi.fn(),
    connectGitHubToken: vi.fn(),
    disconnectGitHub: vi.fn(),
    getGitHubOAuthAuthorizeUrl: vi.fn(),
    listProjectRepositories: vi.fn(),
    connectRepository: vi.fn(),
    getRepository: vi.fn(),
    syncRepository: vi.fn(),
    deleteRepository: vi.fn(),
    listRepositoryFiles: vi.fn(),
    getSourceFileContent: vi.fn(),
  },
}));

vi.mock('../api/knowledgeBaseApi', () => ({
  knowledgeBaseApi: {
    getRepositoryIndexStatus: vi.fn(),
    indexRepository: vi.fn(),
    listRepositoryChunks: vi.fn(),
  },
}));

function renderApp(initialPath) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider>
        <OrganizationProvider>
          <AppRouter />
        </OrganizationProvider>
      </AuthProvider>
    </MemoryRouter>
  );
}

describe('Phase 3 Repository Connection & Details UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
    authApi.fetchCsrf.mockResolvedValue({ csrf_token: 'csrf-123' });
    authApi.refresh.mockResolvedValue({
      user: { id: 'u1', email: 'dev@example.com', full_name: 'Dev User' },
      access: 'token',
    });
    organizationApi.list.mockResolvedValue([
      {
        id: 'org-1',
        name: 'Acme Org',
        slug: 'acme-org',
        current_user_role: 'owner',
        member_count: 1,
        project_count: 1,
      },
    ]);
    projectApi.get.mockResolvedValue({
      id: 'proj-1',
      organization_id: 'org-1',
      organization_name: 'Acme Org',
      name: 'Core Platform',
      description: 'Main workspace',
      current_user_role: 'owner',
    });
    ingestionApi.getGitHubConnection.mockResolvedValue({
      connected: false,
      provider: 'github',
      provider_username: '',
      oauth_configured: false,
    });
  });

  it('validates invalid GitHub URL and connects a public repository', async () => {
    const user = userEvent.setup();
    ingestionApi.listProjectRepositories.mockResolvedValue([]);
    ingestionApi.connectRepository.mockResolvedValue({
      id: 'repo-1',
      project_id: 'proj-1',
      project_name: 'Core Platform',
      provider: 'github',
      repository_url: 'https://github.com/octocat/Hello-World',
      repository_identifier: 'octocat/Hello-World',
      default_branch: 'master',
      latest_commit_sha: '7fd1a60b01f91b314f59955a4e4d4e80d8edf11d',
      is_private: false,
      connection_status: 'synced',
      last_error: '',
      ignored_files_count: 0,
      stored_files: 3,
      skipped_files: 0,
      current_user_role: 'owner',
    });

    renderApp('/projects/proj-1/repositories');

    const urlInput = await screen.findByLabelText(/github repository url/i);
    await user.type(urlInput, 'https://gitlab.com/invalid/repo');
    await user.click(screen.getByRole('button', { name: /connect repository/i }));

    expect(
      await screen.findByText(/enter a valid github repository url/i)
    ).toBeInTheDocument();
    expect(ingestionApi.connectRepository).not.toHaveBeenCalled();

    await user.clear(urlInput);
    await user.type(urlInput, 'https://github.com/octocat/Hello-World');
    await user.click(screen.getByRole('button', { name: /connect repository/i }));

    await waitFor(() => {
      expect(ingestionApi.connectRepository).toHaveBeenCalledWith(
        'proj-1',
        'https://github.com/octocat/Hello-World'
      );
    });

    expect(await screen.findByText('octocat/Hello-World')).toBeInTheDocument();
    expect(screen.getByText('synced')).toBeInTheDocument();
    expect(screen.getByText(/stored files: 3/i)).toBeInTheDocument();
  });

  it('displays repository details, error reporting, file list, and content preview', async () => {
    const user = userEvent.setup();
    ingestionApi.getRepository.mockResolvedValue({
      id: 'repo-2',
      project_id: 'proj-1',
      project_name: 'Core Platform',
      provider: 'github',
      repository_url: 'https://github.com/acme/service',
      repository_identifier: 'acme/service',
      default_branch: 'main',
      latest_commit_sha: 'abcdef1234567890',
      is_private: false,
      connection_status: 'failed',
      last_error: 'GitHub API rate limit exceeded.',
      ignored_files_count: 12,
      stored_files: 1,
      skipped_files: 1,
      current_user_role: 'owner',
    });
    ingestionApi.listRepositoryFiles.mockResolvedValue([
      {
        id: 'file-1',
        file_path: 'src/app.py',
        detected_language: 'python',
        file_size: 24,
        processing_status: 'stored',
        skip_reason: '',
      },
      {
        id: 'file-2',
        file_path: 'assets/logo.png',
        detected_language: 'binary',
        file_size: 4096,
        processing_status: 'skipped_binary',
        skip_reason: 'Binary file extension excluded from text ingestion.',
      },
    ]);
    ingestionApi.getSourceFileContent.mockResolvedValue({
      file: { id: 'file-1', file_path: 'src/app.py' },
      content: 'print("hello from repo")',
    });
    knowledgeBaseApi.getRepositoryIndexStatus.mockResolvedValue({
      indexed_count: 5,
      failed_count: 0,
      pending_count: 0,
    });

    renderApp('/repositories/repo-2');

    expect(await screen.findByText('acme/service')).toBeInTheDocument();
    expect(screen.getByText(/VectorDB: 5 indexed/i)).toBeInTheDocument();
    expect(screen.getByText(/last ingestion error: github api rate limit exceeded\./i)).toBeInTheDocument();
    expect(screen.getByText('src/app.py')).toBeInTheDocument();
    expect(screen.getByText('assets/logo.png')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /view/i }));
    expect(await screen.findByText('print("hello from repo")')).toBeInTheDocument();
  });
});
