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

  it('shows sync progress and Retry Re-sync when stale syncing state has no active worker', async () => {
    ingestionApi.getRepository.mockResolvedValue({
      id: 'repo-sync-1',
      project_id: 'proj-1',
      project_name: 'Core Platform',
      provider: 'github',
      repository_url: 'https://github.com/acme/large',
      repository_identifier: 'acme/large',
      default_branch: 'main',
      latest_commit_sha: '',
      is_private: false,
      connection_status: 'syncing',
      is_job_active: false,
      sync_progress: {
        stage: 'indexing_vectors',
        message: 'Indexing chunks into Qdrant (50 / 100)...',
        files_processed: 20,
        files_total: 40,
        chunks_generated: 100,
        chunks_indexed: 50,
        chunks_total: 100,
      },
      last_error: '',
      ignored_files_count: 2,
      stored_files: 20,
      skipped_files: 0,
      current_user_role: 'owner',
    });
    ingestionApi.listRepositoryFiles.mockResolvedValue([]);
    knowledgeBaseApi.getRepositoryIndexStatus.mockResolvedValue({
      indexed_count: 50,
      failed_count: 0,
      pending_count: 50,
    });

    renderApp('/repositories/repo-sync-1');

    expect(await screen.findByText('acme/large')).toBeInTheDocument();
    expect(screen.getByText(/indexing chunks into qdrant \(50 \/ 100\)/i)).toBeInTheDocument();
    expect(screen.getByText(/qdrant indexed: 50 \/ 100/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /retry re-sync/i })).toBeEnabled();
  });

  it('displays GitHub metadata, commit date, commits, PRs, and issues tabs', async () => {
    const user = userEvent.setup();
    ingestionApi.getRepository.mockResolvedValue({
      id: 'repo-gh-1',
      project_id: 'proj-1',
      project_name: 'Core Platform',
      provider: 'github',
      repository_url: 'https://github.com/acme/dhis',
      repository_identifier: 'acme/dhis',
      default_branch: 'master',
      latest_commit_sha: '4b9d9476661b1234',
      latest_commit_date: '2026-12-09T18:30:00Z',
      latest_commit_author: 'Alice Dev',
      latest_commit_message: 'feat: publish release metadata',
      github_metadata: {
        description: 'Core health info system',
        primary_language: 'Java',
        license_name: 'BSD-3-Clause',
        topics: ['java', 'dhis2'],
        stargazers_count: 150,
        forks_count: 80,
        open_issues_count: 14,
        recent_commits: [
          {
            sha: '4b9d9476661b1234',
            short_sha: '4b9d9476661b',
            message: 'feat: publish release metadata',
            author: 'Alice Dev',
            date: '2026-12-09T18:30:00Z',
            html_url: 'https://github.com/acme/dhis/commit/4b9d9476661b',
          },
        ],
        recent_pull_requests: [
          {
            number: 88,
            title: 'Speed up tarball ingestion',
            state: 'open',
            author: 'alice',
            head_branch: 'feat/fast',
            base_branch: 'master',
            updated_at: '2026-12-09T17:00:00Z',
            html_url: 'https://github.com/acme/dhis/pull/88',
          },
        ],
        recent_issues: [
          {
            number: 99,
            title: 'Capture commit timestamp cleanly',
            state: 'open',
            author: 'bob',
            labels: ['enhancement'],
            updated_at: '2026-12-09T15:00:00Z',
            html_url: 'https://github.com/acme/dhis/issues/99',
          },
        ],
        branches: [{ name: 'master', sha: '4b9d9476661b1234', protected: true }],
        releases: [{ tag_name: 'v2.41.0', name: '2.41.0', published_at: '2026-12-01T00:00:00Z' }],
        languages: [{ language: 'Java', bytes: 8000, percentage: 80.0 }],
        contributors: [{ login: 'alice', contributions: 210, html_url: 'https://github.com/alice' }],
        workflow_runs: [
          {
            id: 55,
            name: 'Maven CI',
            display_title: 'Build and test',
            status: 'completed',
            conclusion: 'success',
            head_branch: 'master',
            updated_at: '2026-12-09T18:40:00Z',
          },
        ],
      },
      is_private: false,
      connection_status: 'synced',
      last_error: '',
      ignored_files_count: 5,
      stored_files: 100,
      skipped_files: 2,
      current_user_role: 'owner',
    });
    ingestionApi.listRepositoryFiles.mockResolvedValue([]);
    knowledgeBaseApi.getRepositoryIndexStatus.mockResolvedValue({
      indexed_count: 120,
      on_demand_count: 15,
      failed_count: 0,
      pending_count: 0,
    });

    renderApp('/repositories/repo-gh-1');

    expect(await screen.findByText('acme/dhis')).toBeInTheDocument();
    expect(screen.getByText(/VectorDB: 120 indexed \(15 cached\)/i)).toBeInTheDocument();
    expect(screen.getByText('Core health info system')).toBeInTheDocument();
    expect(screen.getByText(/by alice dev/i)).toBeInTheDocument();
    expect(screen.getByText(/★ 150 · forks 80 · issues 14/i)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /commits \(1\)/i }));
    expect(await screen.findByText(/view commit/i)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /pull requests \(1\)/i }));
    expect(await screen.findByText(/#88 speed up tarball ingestion/i)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /issues \(1\)/i }));
    expect(await screen.findByText(/#99 capture commit timestamp cleanly/i)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /branches \(1\)/i }));
    expect(await screen.findByText('2.41.0')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /insights & ci/i }));
    expect(await screen.findByText(/80%/i)).toBeInTheDocument();
    expect(await screen.findByText(/210 commits/i)).toBeInTheDocument();
    expect(await screen.findByText(/maven ci/i)).toBeInTheDocument();
  });
});
