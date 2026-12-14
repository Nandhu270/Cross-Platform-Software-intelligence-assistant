import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { authApi } from '../api/authApi';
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
    listArchived: vi.fn(),
    create: vi.fn(),
    get: vi.fn(),
    update: vi.fn(),
    archive: vi.fn(),
    unarchive: vi.fn(),
    listMembers: vi.fn(),
    addMember: vi.fn(),
    updateMemberRole: vi.fn(),
    removeMember: vi.fn(),
  },
}));

vi.mock('../api/projectApi', () => ({
  projectApi: {
    listByOrganization: vi.fn(),
    listArchivedByOrganization: vi.fn(),
    create: vi.fn(),
    get: vi.fn(),
    update: vi.fn(),
    archive: vi.fn(),
    unarchive: vi.fn(),
  },
}));

function renderAuthenticatedApp(initialPath = '/dashboard') {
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

describe('Phase 2 Organizations, Switching & Projects UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
    authApi.fetchCsrf.mockResolvedValue({ csrf_token: 'csrf-123' });
    authApi.refresh.mockResolvedValue({
      user: {
        id: 'user-1',
        email: 'alice@example.com',
        full_name: 'Alice Engineer',
      },
      access: 'access-token',
    });
    organizationApi.listArchived.mockResolvedValue([]);
    projectApi.listArchivedByOrganization.mockResolvedValue([]);
    organizationApi.listMembers.mockResolvedValue([
      {
        id: 'mem-1',
        user_id: 'user-1',
        email: 'alice@example.com',
        full_name: 'Alice Engineer',
        role: 'owner',
      },
    ]);
  });

  it('switches active organization and reloads projects for the selected tenant', async () => {
    const user = userEvent.setup();
    const orgA = {
      id: 'org-a',
      name: 'Alpha Org',
      slug: 'alpha-org',
      current_user_role: 'owner',
      member_count: 1,
      project_count: 1,
    };
    const orgB = {
      id: 'org-b',
      name: 'Beta Org',
      slug: 'beta-org',
      current_user_role: 'viewer',
      member_count: 3,
      project_count: 1,
    };

    organizationApi.list.mockResolvedValue([orgA, orgB]);
    projectApi.listByOrganization.mockImplementation(async (orgId) => {
      if (orgId === 'org-a') {
        return [
          {
            id: 'proj-a1',
            organization_id: 'org-a',
            organization_name: 'Alpha Org',
            name: 'Alpha Core API',
            description: 'Backend API',
            created_by_email: 'alice@example.com',
            current_user_role: 'owner',
          },
        ];
      }
      return [
        {
          id: 'proj-b1',
          organization_id: 'org-b',
          organization_name: 'Beta Org',
          name: 'Beta Analytics',
          description: 'Read-only analytics',
          created_by_email: 'bob@example.com',
          current_user_role: 'viewer',
        },
      ];
    });

    renderAuthenticatedApp('/dashboard');

    expect(await screen.findByText('Alpha Core API')).toBeInTheDocument();

    const switcher = screen.getByLabelText(/active organization/i);
    await user.selectOptions(switcher, 'org-b');

    expect(await screen.findByText('Beta Analytics')).toBeInTheDocument();
    expect(screen.queryByText('Alpha Core API')).not.toBeInTheDocument();
  });

  it('creates an organization on the organizations page', async () => {
    const user = userEvent.setup();
    organizationApi.list.mockResolvedValue([]);
    organizationApi.create.mockResolvedValue({
      id: 'org-new',
      name: 'Delta Systems',
      slug: 'delta-systems',
      current_user_role: 'owner',
      member_count: 1,
      project_count: 0,
    });

    renderAuthenticatedApp('/organizations');

    await user.type(await screen.findByLabelText(/organization name/i), 'Delta Systems');
    await user.click(screen.getByRole('button', { name: /create organization/i }));

    await waitFor(() => {
      expect(organizationApi.create).toHaveBeenCalledWith({
        name: 'Delta Systems',
      });
    });

    expect(
      await screen.findByText(/created organization "delta systems"/i)
    ).toBeInTheDocument();
  });

  it('hides project creation form for Viewer role and allows Member+ to create projects', async () => {
    const user = userEvent.setup();
    const viewerOrg = {
      id: 'org-view',
      name: 'ReadOnly Org',
      slug: 'readonly-org',
      current_user_role: 'viewer',
      member_count: 2,
      project_count: 0,
    };
    const memberOrg = {
      id: 'org-mem',
      name: 'Builder Org',
      slug: 'builder-org',
      current_user_role: 'member',
      member_count: 2,
      project_count: 0,
    };

    organizationApi.list.mockResolvedValue([viewerOrg, memberOrg]);
    projectApi.listByOrganization.mockResolvedValue([]);
    projectApi.create.mockResolvedValue({
      id: 'proj-new',
      organization_id: 'org-mem',
      organization_name: 'Builder Org',
      name: 'Ingestion Worker',
      description: 'Code parser service',
      created_by_email: 'alice@example.com',
      current_user_role: 'member',
    });

    renderAuthenticatedApp('/projects');

    expect(
      await screen.findByText(/your role in readonly org is viewer/i)
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /create project/i })
    ).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText(/active organization/i), 'org-mem');

    await user.type(await screen.findByLabelText(/project name/i), 'Ingestion Worker');
    await user.type(screen.getByLabelText(/description/i), 'Code parser service');
    await user.click(screen.getByRole('button', { name: /create project/i }));

    await waitFor(() => {
      expect(projectApi.create).toHaveBeenCalledWith('org-mem', {
        name: 'Ingestion Worker',
        description: 'Code parser service',
      });
    });

    expect(await screen.findByText('Ingestion Worker')).toBeInTheDocument();
  });

  it('shows archived organizations and lets owners unarchive them', async () => {
    const user = userEvent.setup();
    const archivedOrg = {
      id: 'org-arch-1',
      name: 'Legacy Org',
      slug: 'legacy-org',
      current_user_role: 'owner',
      is_archived: true,
      member_count: 1,
      project_count: 0,
    };

    organizationApi.list.mockResolvedValue([]);
    organizationApi.listArchived.mockResolvedValue([archivedOrg]);
    organizationApi.unarchive.mockResolvedValue({
      ...archivedOrg,
      is_archived: false,
    });

    renderAuthenticatedApp('/organizations');

    expect(await screen.findByText(/archived organizations \(1\)/i)).toBeInTheDocument();
    expect(screen.getByText('Legacy Org')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^unarchive$/i }));

    await waitFor(() => {
      expect(organizationApi.unarchive).toHaveBeenCalledWith('org-arch-1');
    });
    expect(
      await screen.findByText(/unarchived organization "legacy org"/i)
    ).toBeInTheDocument();
  });

  it('shows archived projects and lets owners/admins unarchive them', async () => {
    const user = userEvent.setup();
    const ownerOrg = {
      id: 'org-1',
      name: 'Alpha Org',
      slug: 'alpha-org',
      current_user_role: 'owner',
      member_count: 1,
      project_count: 0,
    };
    const archivedProject = {
      id: 'proj-arch-1',
      organization_id: 'org-1',
      organization_name: 'Alpha Org',
      name: 'Retired Service',
      description: 'Archived microservice',
      created_by_email: 'alice@example.com',
      current_user_role: 'owner',
      is_archived: true,
    };

    organizationApi.list.mockResolvedValue([ownerOrg]);
    projectApi.listByOrganization.mockResolvedValue([]);
    projectApi.listArchivedByOrganization.mockResolvedValue([archivedProject]);
    projectApi.unarchive.mockResolvedValue({
      ...archivedProject,
      is_archived: false,
    });

    renderAuthenticatedApp('/projects');

    expect(await screen.findByText(/archived projects \(1\)/i)).toBeInTheDocument();
    expect(screen.getByText('Retired Service')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^unarchive$/i }));

    await waitFor(() => {
      expect(projectApi.unarchive).toHaveBeenCalledWith('proj-arch-1');
    });
    expect(
      await screen.findByText(/project "retired service" unarchived/i)
    ).toBeInTheDocument();
  });
});
