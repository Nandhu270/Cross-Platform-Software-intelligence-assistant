import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { JiraIntegrationSection } from '../components/jira/JiraIntegrationSection';
import { CitationList } from '../components/assistant/CitationList';
import { jiraApi } from '../api/jiraApi';

vi.mock('../api/jiraApi', () => ({
  jiraApi: {
    listProjectSources: vi.fn(),
    syncProjectSource: vi.fn(),
    resyncProjectSource: vi.fn(),
    deleteProjectSource: vi.fn(),
    deleteConnection: vi.fn(),
  },
}));

describe('JiraIntegrationSection', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders synced Jira links and syncs a pasted Jira issue URL', async () => {
    jiraApi.listProjectSources
      .mockResolvedValueOnce({
        sources: [],
        issues: [],
        connections: [],
      })
      .mockResolvedValueOnce({
        sources: [
          {
            id: 'src-1',
            source_url: 'https://dhis2.atlassian.net/browse/DHIS2-22596',
            issue_key: 'DHIS2-22596',
            project_key: 'DHIS2',
            target_type: 'issue',
            issues_synced_count: 1,
            connection_status: 'synced',
            last_error: '',
          },
        ],
        issues: [
          {
            id: 'ext-1',
            issue_key: 'DHIS2-22596',
            summary: 'Route API forwards multipart file part twice',
            issue_status: 'In Progress',
            source_url: 'https://dhis2.atlassian.net/browse/DHIS2-22596',
          },
        ],
        connections: [
          {
            id: 'conn-1',
            base_url: 'https://dhis2.atlassian.net',
            user_email: 'dev@example.com',
            auth_type: 'basic',
            has_token: true,
          },
        ],
      });

    jiraApi.syncProjectSource.mockResolvedValueOnce({
      source: { id: 'src-1', issues_synced_count: 1 },
      issues_synced: [{ issue_key: 'DHIS2-22596' }],
      graph_summary: { entities_count: 14, relationships_count: 20 },
    });

    render(
      <MemoryRouter>
        <JiraIntegrationSection projectId="proj-1" canEdit={true} />
      </MemoryRouter>
    );

    const urlInput = screen.getByLabelText('Jira Issue or Project URL');
    fireEvent.change(urlInput, {
      target: { value: 'https://dhis2.atlassian.net/browse/DHIS2-22596' },
    });

    fireEvent.click(screen.getByText(/\+ Private Jira credentials/i));
    fireEvent.change(screen.getByPlaceholderText('you@company.com'), {
      target: { value: 'dev@example.com' },
    });
    fireEvent.change(screen.getByPlaceholderText('Paste Jira API token or PAT'), {
      target: { value: 'jira-secret-token' },
    });

    fireEvent.click(screen.getByRole('button', { name: 'Sync Jira Link' }));

    await waitFor(() => {
      expect(jiraApi.syncProjectSource).toHaveBeenCalledWith(
        'proj-1',
        expect.objectContaining({
          jira_url: 'https://dhis2.atlassian.net/browse/DHIS2-22596',
          email: 'dev@example.com',
          api_token: 'jira-secret-token',
          save_credentials: true,
        })
      );
    });

    await waitFor(() => {
      expect(
        screen.getByText(/Synced 1 Jira issue into Qdrant/i)
      ).toBeInTheDocument();
      expect(
        screen.queryByText(/Indexed Jira Issues/i)
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText('Route API forwards multipart file part twice')
      ).not.toBeInTheDocument();
    });
  });

  it('displays Jira label on Jira citations instead of GitHub', () => {
    render(
      <MemoryRouter>
        <CitationList
          citations={[
            {
              label: 'C1',
              chunk_id: 'jira-c1',
              file_path: 'jira/DHIS2-22596.json',
              start_line: 1,
              end_line: 10,
              document_type: 'jira_issue',
              source_url: 'https://dhis2.atlassian.net/browse/DHIS2-22596',
              referenced_in_answer: true,
            },
          ]}
        />
      </MemoryRouter>
    );

    expect(screen.getByText('Jira')).toBeInTheDocument();
    expect(screen.queryByText('GitHub')).not.toBeInTheDocument();
  });

  it('supports per-source Re-sync, Re-sync All, and displays last synced timestamp', async () => {
    const mockedSources = [
      {
        id: 'src-1',
        source_url: 'https://dhis2.atlassian.net/jira/software/projects/DHIS2/issues',
        issue_key: '',
        project_key: 'DHIS2',
        target_type: 'project',
        issues_synced_count: 5,
        connection_status: 'synced',
        last_synced_at: '2026-12-30T06:00:00Z',
        last_error: '',
      },
      {
        id: 'src-2',
        source_url: 'https://dhis2.atlassian.net/browse/DHIS2-22874',
        issue_key: 'DHIS2-22874',
        project_key: 'DHIS2',
        target_type: 'issue',
        issues_synced_count: 1,
        connection_status: 'synced',
        last_synced_at: '2026-12-30T06:05:00Z',
        last_error: '',
      },
    ];
    jiraApi.listProjectSources.mockResolvedValue({
      sources: mockedSources,
      issues: [],
      connections: [],
    });
    jiraApi.resyncProjectSource
      .mockResolvedValueOnce({ source: { id: 'src-1' }, issues_synced: [{ issue_key: 'DHIS2-22874' }] })
      .mockResolvedValueOnce({ source: { id: 'src-1' }, issues_synced: [{ issue_key: 'DHIS2-22874' }] })
      .mockResolvedValueOnce({ source: { id: 'src-2' }, issues_synced: [{ issue_key: 'DHIS2-22874' }] });

    render(
      <MemoryRouter>
        <JiraIntegrationSection projectId="proj-1" canEdit={true} />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getAllByText(/Last synced:/i)).toHaveLength(2);
    });

    // Click per-source Re-sync on the first connected Jira link
    const resyncButtons = screen.getAllByRole('button', { name: 'Re-sync' });
    fireEvent.click(resyncButtons[0]);
    await waitFor(() => {
      expect(jiraApi.resyncProjectSource).toHaveBeenCalledWith('proj-1', 'src-1');
    });

    // Click header Re-sync All button
    fireEvent.click(screen.getByRole('button', { name: 'Re-sync All' }));
    await waitFor(() => {
      expect(jiraApi.resyncProjectSource).toHaveBeenCalledWith('proj-1', 'src-1');
      expect(jiraApi.resyncProjectSource).toHaveBeenCalledWith('proj-1', 'src-2');
      expect(screen.getByText(/Re-synced 2\/2 Jira sources/i)).toBeInTheDocument();
    });
  });
});
