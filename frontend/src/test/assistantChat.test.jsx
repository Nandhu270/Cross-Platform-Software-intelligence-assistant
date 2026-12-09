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
});
