import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { assistantApi } from '../api/assistantApi';
import { authApi } from '../api/authApi';
import { organizationApi } from '../api/organizationApi';
import { projectApi } from '../api/projectApi';
import { setAccessToken } from '../api/httpClient';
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
    list: vi.fn().mockResolvedValue([{ id: 'org-1', name: 'Acme Org', slug: 'acme' }]),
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

vi.mock('../api/assistantApi', () => ({
  assistantApi: {
    getHealth: vi.fn(),
    listConversations: vi.fn(),
    getConversation: vi.fn(),
    deleteConversation: vi.fn(),
    askQuestion: vi.fn(),
  },
}));

function renderChatRoute(projectId = 'proj-1') {
  setAccessToken('test-token');
  authApi.fetchCsrf.mockResolvedValue({ csrf_token: 'csrf-123' });
  authApi.refresh.mockResolvedValue({
    user: {
      id: 'user-1',
      email: 'dev@example.com',
      full_name: 'Dev User',
    },
    access: 'test-token',
  });
  authApi.getMe.mockResolvedValue({
    id: 'user-1',
    email: 'dev@example.com',
    full_name: 'Dev User',
  });
  return render(
    <MemoryRouter initialEntries={[`/projects/${projectId}/chat`]}>
      <AuthProvider>
        <OrganizationProvider>
          <AppRouter />
        </OrganizationProvider>
      </AuthProvider>
    </MemoryRouter>
  );
}

describe('Phase 7 Frontend Project AI Chat & Citations', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    projectApi.get.mockResolvedValue({
      id: 'proj-1',
      name: 'Auth Service',
      organization_name: 'Acme Org',
      current_user_role: 'owner',
    });
    assistantApi.listConversations.mockResolvedValue([]);
  });

  it('validates empty question and submits grounded chat with clickable citations', async () => {
    const user = userEvent.setup();
    assistantApi.askQuestion.mockResolvedValue({
      conversation: {
        id: 'conv-1',
        project_id: 'proj-1',
        title: 'How does verify_token work?',
      },
      user_message: {
        id: 'msg-u1',
        role: 'user',
        content: 'How does verify_token work?',
      },
      assistant_message: {
        id: 'msg-a1',
        role: 'assistant',
        content: 'Observed in [C1]: verify_token validates incoming JWT tokens.',
        evidence_status: 'grounded',
        model_used: 'openai/gpt-oss-120b',
        token_usage: { total_tokens: 150 },
        citations: [
          {
            label: 'C1',
            chunk_id: 'chunk-1',
            document_id: 'file-10',
            repository_id: 'repo-20',
            file_path: 'src/auth/jwt.py',
            start_line: 12,
            end_line: 29,
            language: 'python',
            symbol_name: 'verify_token',
            referenced_in_answer: true,
          },
        ],
      },
      retrieved_count: 1,
    });

    assistantApi.listConversations
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          id: 'conv-1',
          project_id: 'proj-1',
          title: 'How does verify_token work?',
          message_count: 2,
        },
      ]);

    renderChatRoute('proj-1');

    const askButton = await screen.findByRole('button', { name: /ask assistant/i });
    await user.click(askButton);
    expect(await screen.findByText(/please enter a question/i)).toBeInTheDocument();
    expect(assistantApi.askQuestion).not.toHaveBeenCalled();

    const textarea = screen.getByLabelText(/project question/i);
    await user.type(textarea, 'How does verify_token work?');
    await user.click(askButton);

    expect(await screen.findByText(/grounded in project sources/i)).toBeInTheDocument();
    expect(screen.getByText(/verify_token validates incoming jwt tokens/i)).toBeInTheDocument();

    const citationLink = screen.getByRole('link', { name: /src\/auth\/jwt\.py:12-29/i });
    expect(citationLink).toHaveAttribute(
      'href',
      '/repositories/repo-20?fileId=file-10&startLine=12&endLine=29'
    );
  });

  it('loads saved conversation history and displays insufficient context errors cleanly', async () => {
    const user = userEvent.setup();
    assistantApi.listConversations.mockResolvedValue([
      {
        id: 'conv-old',
        project_id: 'proj-1',
        title: 'Previous architecture chat',
        message_count: 2,
      },
    ]);
    assistantApi.getConversation.mockResolvedValue({
      id: 'conv-old',
      project_id: 'proj-1',
      title: 'Previous architecture chat',
      messages: [
        { id: 'm1', role: 'user', content: 'Where is billing handled?' },
        {
          id: 'm2',
          role: 'assistant',
          content: 'Insufficient context: no billing files found.',
          evidence_status: 'insufficient_context',
          citations: [],
        },
      ],
    });
    assistantApi.askQuestion.mockRejectedValue({
      response: {
        data: {
          error: {
            message: 'Configured Groq model is unavailable or unsupported.',
          },
        },
      },
    });

    renderChatRoute('proj-1');

    const historyItem = await screen.findByText(/previous architecture chat/i);
    await user.click(historyItem);

    expect(await screen.findByText(/insufficient context: no billing files found/i)).toBeInTheDocument();
    expect(screen.getByText(/^Insufficient context$/i)).toBeInTheDocument();

    const textarea = screen.getByLabelText(/project question/i);
    await user.type(textarea, 'Follow-up question');
    await user.click(screen.getByRole('button', { name: /ask assistant/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/configured groq model is unavailable or unsupported/i)
      ).toBeInTheDocument();
    });
    // Question input is preserved when Groq fails (no fake success/reset)
    expect(textarea).toHaveValue('Follow-up question');
  });

  it('renders quick-reply chips on clarification messages and sends clicked option in same conversation', async () => {
    const user = userEvent.setup();
    assistantApi.askQuestion
      .mockResolvedValueOnce({
        conversation: {
          id: 'conv-clarify',
          project_id: 'proj-1',
          title: 'Top contributors',
        },
        user_message: {
          id: 'msg-u1',
          role: 'user',
          content: 'Top contributors',
        },
        assistant_message: {
          id: 'msg-a1',
          role: 'assistant',
          content: 'Which contributor type would you like?\n- **User**\n- **Bot**\n- **All**',
          evidence_status: 'grounded',
          suggested_replies: ['User', 'Bot', 'All'],
          citations: [],
        },
      })
      .mockResolvedValueOnce({
        conversation: {
          id: 'conv-clarify',
          project_id: 'proj-1',
          title: 'Top contributors',
        },
        user_message: {
          id: 'msg-u2',
          role: 'user',
          content: 'User',
        },
        assistant_message: {
          id: 'msg-a2',
          role: 'assistant',
          content: 'Top User contributor: larshelge (3288).',
          evidence_status: 'grounded',
          suggested_replies: [],
          citations: [],
        },
      });

    renderChatRoute('proj-1');
    const textarea = await screen.findByLabelText(/project question/i);
    await user.type(textarea, 'Top contributors');
    await user.click(screen.getByRole('button', { name: /ask assistant/i }));

    const userChip = await screen.findByRole('button', { name: 'User' });
    expect(screen.getByRole('button', { name: 'Bot' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'All' })).toBeInTheDocument();

    await user.click(userChip);

    expect(assistantApi.askQuestion).toHaveBeenLastCalledWith('proj-1', {
      question: 'User',
      mode: 'hybrid',
      conversation_id: 'conv-clarify',
    });
    expect(await screen.findByText(/top user contributor: larshelge/i)).toBeInTheDocument();
  });

  it('renders formatted markdown, loading skeleton, and bundled GitHub source links cleanly', async () => {
    const user = userEvent.setup();
    let resolveAsk;
    assistantApi.askQuestion.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveAsk = resolve;
        })
    );

    renderChatRoute('proj-1');
    const textarea = await screen.findByLabelText(/project question/i);
    await user.type(textarea, 'Who are the top contributors?');
    await user.click(screen.getByRole('button', { name: /ask assistant/i }));

    // Professional loading skeleton appears while awaiting response
    expect(await screen.findByRole('status', { name: /analyzing project sources/i })).toBeInTheDocument();

    resolveAsk({
      conversation: {
        id: 'conv-ui',
        project_id: 'proj-1',
        title: 'Who are the top contributors?',
      },
      user_message: {
        id: 'msg-u-ui',
        role: 'user',
        content: 'Who are the top contributors?',
      },
      assistant_message: {
        id: 'msg-a-ui',
        role: 'assistant',
        content:
          '**Top contributors**\n\n- **larshelge** — 3,288 contributions [C1]\n- **zubaira** — 791 contributions [C2]\n\n| Section | Key Details |\n|---|---|\n| Fields | - layout (Layout)<br>- items (List\\<DashboardItem\\>)<br>- embedded (EmbeddedDashboard) |',
        evidence_status: 'grounded',
        suggested_replies: [],
        citations: [
          {
            label: 'C1',
            chunk_id: 'chunk-ins-1',
            file_path: 'github/REPOSITORY_INSIGHTS.md',
            start_line: 10,
            end_line: 20,
            language: 'markdown',
            github_url: 'https://github.com/dhis2/dhis2-core',
            referenced_in_answer: true,
          },
          {
            label: 'C2',
            chunk_id: 'chunk-ins-2',
            file_path: 'github/REPOSITORY_INSIGHTS.md',
            start_line: 21,
            end_line: 35,
            language: 'markdown',
            github_url: 'https://github.com/dhis2/dhis2-core',
            referenced_in_answer: true,
          },
          {
            label: 'C3',
            chunk_id: 'chunk-noise-1',
            file_path: '.mailmap',
            start_line: 1,
            end_line: 10,
            language: 'text',
            github_url: 'https://github.com/dhis2/dhis2-core/blob/master/.mailmap#L1-L10',
            referenced_in_answer: false,
          },
        ],
      },
    });

    // Formatted bold text without raw ** markers and <br> converted cleanly inside tables
    expect(await screen.findByText('larshelge')).toBeInTheDocument();
    expect(screen.queryByText(/\*\*larshelge\*\*/)).not.toBeInTheDocument();
    expect(screen.queryByText(/<br>/)).not.toBeInTheDocument();
    expect(screen.getByText(/- layout \(Layout\)/)).toBeInTheDocument();
    expect(screen.getByText(/- items \(List<DashboardItem>\)/)).toBeInTheDocument();
    expect(screen.getByText(/- embedded \(EmbeddedDashboard\)/)).toBeInTheDocument();

    // C1 and C2 from the same source are bundled into 1 cited source row with direct GitHub link
    expect(screen.getByText(/cited sources \(1\)/i)).toBeInTheDocument();
    expect(screen.getByText(/\[C1, C2\]/)).toBeInTheDocument();

    const ghLink = screen.getByRole('link', { name: /^github$/i });
    expect(ghLink).toHaveAttribute('href', 'https://github.com/dhis2/dhis2-core');
    expect(ghLink).toHaveAttribute('target', '_blank');

    // Unreferenced chunk C3 is collapsed until expanded
    expect(screen.queryByText('.mailmap:1-10')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /\+ 1 additional context source/i }));
    expect(await screen.findByText('.mailmap:1-10')).toBeInTheDocument();
  });

  it('renders full retrieved source code inside a scrollable viewer with line numbers', async () => {
    const user = userEvent.setup();
    assistantApi.askQuestion.mockResolvedValue({
      conversation: {
        id: 'conv-code',
        project_id: 'proj-1',
        title: 'Show me the full code of Dashboard.java',
      },
      user_message: {
        id: 'msg-u-code',
        role: 'user',
        content: 'Show me the full code of Dashboard.java',
      },
      assistant_message: {
        id: 'msg-a-code',
        role: 'assistant',
        content: 'Attached the complete source file for Dashboard.java [C1].',
        evidence_status: 'grounded',
        suggested_replies: [],
        code_snippets: [
          {
            file_path: 'dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java',
            language: 'java',
            commit_sha: 'ffb40bcdb7c9',
            line_count: 4,
            shown_line_count: 4,
            truncated: false,
            source: 'github',
            github_url:
              'https://github.com/dhis2/dhis2-core/blob/ffb40bcdb7c9/dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java',
            content:
              'package org.hisp.dhis.dashboard;\nimport jakarta.persistence.Entity;\npublic class Dashboard {\n}',
          },
        ],
        citations: [
          {
            label: 'C1',
            chunk_id: 'c1',
            file_path: 'dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java',
            start_line: 1,
            end_line: 4,
            language: 'java',
            github_url:
              'https://github.com/dhis2/dhis2-core/blob/ffb40bcdb7c9/dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java#L1-L4',
            referenced_in_answer: true,
          },
        ],
      },
    });

    renderChatRoute('proj-1');
    const textarea = await screen.findByLabelText(/project question/i);
    await user.type(textarea, 'Show me the full code of Dashboard.java');
    await user.click(screen.getByRole('button', { name: /ask assistant/i }));

    const scrollViewer = await screen.findByTestId('scrollable-code-viewer');
    expect(scrollViewer).toHaveClass('overflow-y-auto', 'overflow-x-auto', 'max-h-[380px]');
    expect(screen.getByText('4 lines')).toBeInTheDocument();
    expect(screen.getByText(/import jakarta\.persistence\.Entity;/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /copy code/i })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^expand$/i }));
    expect(scrollViewer).toHaveClass('max-h-[75vh]');
  });

  it('displays sliced line-range header and offset line numbers for line-range code snippets', async () => {
    const user = userEvent.setup();
    assistantApi.askQuestion.mockResolvedValue({
      conversation: {
        id: 'conv-slice',
        project_id: 'proj-1',
        title: 'Give me lines 367-374',
      },
      user_message: {
        id: 'msg-u-slice',
        role: 'user',
        content: 'Give me the code from line no 367 - 374',
      },
      assistant_message: {
        id: 'msg-a-slice',
        role: 'assistant',
        content: 'Observed in [C1]: getHref() spans lines 367–374.',
        evidence_status: 'grounded',
        suggested_replies: [],
        code_snippets: [
          {
            file_path: 'dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java',
            language: 'java',
            commit_sha: 'ffb40bcdb7c9',
            start_line: 367,
            end_line: 368,
            line_count: 2,
            shown_line_count: 2,
            truncated: false,
            source: 'github',
            github_url:
              'https://github.com/dhis2/dhis2-core/blob/ffb40bcdb7c9/dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java#L367-L368',
            content: '@Override\npublic String getHref() { return href; }',
          },
        ],
        citations: [],
      },
    });

    renderChatRoute('proj-1');
    const textarea = await screen.findByLabelText(/project question/i);
    await user.type(textarea, 'Give me the code from line no 367 - 374');
    await user.click(screen.getByRole('button', { name: /ask assistant/i }));

    expect(await screen.findByText('Lines 367-368 (2)')).toBeInTheDocument();
    expect(screen.getByText('367')).toBeInTheDocument();
    expect(screen.getByText('368')).toBeInTheDocument();
  });
});
