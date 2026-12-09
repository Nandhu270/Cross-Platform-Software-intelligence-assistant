import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { assistantApi } from '../api/assistantApi';
import { projectApi } from '../api/projectApi';
import { ChatMessageBubble } from '../components/assistant/ChatMessageBubble';
import { Alert } from '../components/common/Alert';
import { LoadingSpinner } from '../components/common/LoadingSpinner';
import { AppLayout } from '../components/layout/AppLayout';
import { extractApiError } from '../utils/validators';

export function ProjectChatPage() {
  const { projectId } = useParams();

  const [project, setProject] = useState(null);
  const [conversations, setConversations] = useState([]);
  const [activeConversationId, setActiveConversationId] = useState(null);
  const [messages, setMessages] = useState([]);

  const [question, setQuestion] = useState('');
  const [mode, setMode] = useState('hybrid');
  const [languageFilter, setLanguageFilter] = useState('');

  const [loadingPage, setLoadingPage] = useState(true);
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');

  const loadWorkspace = useCallback(async () => {
    setLoadingPage(true);
    setError('');
    try {
      const [projectData, conversationList] = await Promise.all([
        projectApi.get(projectId),
        assistantApi.listConversations(projectId),
      ]);
      setProject(projectData);
      setConversations(conversationList);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoadingPage(false);
    }
  }, [projectId]);

  useEffect(() => {
    loadWorkspace();
  }, [loadWorkspace]);

  async function handleSelectConversation(conversationId) {
    setActiveConversationId(conversationId);
    setLoadingConversation(true);
    setError('');
    try {
      const detail = await assistantApi.getConversation(projectId, conversationId);
      setMessages(detail.messages || []);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setLoadingConversation(false);
    }
  }

  function handleStartNewConversation() {
    setActiveConversationId(null);
    setMessages([]);
    setError('');
  }

  async function handleDeleteConversation(conversationId) {
    setError('');
    try {
      await assistantApi.deleteConversation(projectId, conversationId);
      setConversations((prev) => prev.filter((item) => item.id !== conversationId));
      if (activeConversationId === conversationId) {
        setActiveConversationId(null);
        setMessages([]);
      }
    } catch (err) {
      setError(extractApiError(err).message);
    }
  }

  async function handleSubmit(event) {
    event.preventDefault();
    const trimmed = question.trim();
    if (!trimmed) {
      setError('Please enter a question about this project.');
      return;
    }

    setSending(true);
    setError('');
    try {
      const payload = {
        question: trimmed,
        mode,
        ...(activeConversationId ? { conversation_id: activeConversationId } : {}),
        ...(languageFilter.trim() ? { language: languageFilter.trim() } : {}),
      };
      const result = await assistantApi.askQuestion(projectId, payload);
      setActiveConversationId(result.conversation.id);
      setMessages((prev) => [...prev, result.user_message, result.assistant_message]);
      setQuestion('');

      const updatedConversations = await assistantApi.listConversations(projectId);
      setConversations(updatedConversations);
    } catch (err) {
      setError(extractApiError(err).message);
    } finally {
      setSending(false);
    }
  }

  if (loadingPage && !project) {
    return (
      <AppLayout>
        <LoadingSpinner label="Loading AI assistant workspace..." />
      </AppLayout>
    );
  }

  if (!project) {
    return (
      <AppLayout>
        <div className="space-y-4">
          <Alert variant="error">{error}</Alert>
          <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-6 text-sm text-slate-300">
            Project not found or you do not have access to this workspace.
          </div>
        </div>
      </AppLayout>
    );
  }

  return (
    <AppLayout>
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <Link
              to={`/projects/${project.id}`}
              className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
            >
              ← Back to {project.name}
            </Link>
            <h1 className="mt-1 text-2xl font-semibold text-white">
              Project AI Assistant
            </h1>
            <p className="text-xs text-slate-400">
              {project.organization_name} · Grounded RAG answers with source file &amp; line citations
            </p>
          </div>
          <Link
            to={`/projects/${project.id}/repositories`}
            className="rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 transition"
          >
            Manage repositories
          </Link>
        </div>

        <Alert variant="error">{error}</Alert>

        <div className="grid gap-6 lg:grid-cols-[280px_1fr]">
          <aside className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4 space-y-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-white">Conversations</h2>
              <button
                type="button"
                onClick={handleStartNewConversation}
                className="rounded-lg bg-indigo-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-indigo-500 transition"
              >
                New chat
              </button>
            </div>

            {conversations.length === 0 ? (
              <p className="text-xs text-slate-400">
                No previous conversations in this project yet.
              </p>
            ) : (
              <ul className="space-y-2">
                {conversations.map((conv) => {
                  const isActive = conv.id === activeConversationId;
                  return (
                    <li
                      key={conv.id}
                      className={`rounded-xl border p-2.5 transition ${
                        isActive
                          ? 'border-indigo-500/60 bg-indigo-950/40'
                          : 'border-slate-800 bg-slate-950/60 hover:border-slate-700'
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => handleSelectConversation(conv.id)}
                        className="w-full text-left"
                      >
                        <p className="line-clamp-2 text-xs font-medium text-slate-100">
                          {conv.title}
                        </p>
                        <p className="mt-1 text-[11px] text-slate-400">
                          {conv.message_count ?? 0} messages
                        </p>
                      </button>
                      <div className="mt-2 flex justify-end">
                        <button
                          type="button"
                          onClick={() => handleDeleteConversation(conv.id)}
                          aria-label={`Delete conversation ${conv.title}`}
                          className="text-[11px] text-rose-400 hover:text-rose-300"
                        >
                          Delete
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </aside>

          <section className="flex min-h-[540px] flex-col justify-between rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="space-y-4 overflow-y-auto pr-1">
              {loadingConversation ? (
                <LoadingSpinner label="Loading conversation..." />
              ) : messages.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-700 bg-slate-950/50 p-8 text-center space-y-2">
                  <p className="text-sm font-medium text-slate-200">
                    Ask a question about indexed code or documentation in {project.name}
                  </p>
                  <p className="text-xs text-slate-400">
                    Retrieval searches Qdrant strictly inside this project, cites retrieved file paths and line ranges, and reports when context is insufficient.
                  </p>
                </div>
              ) : (
                messages.map((msg) => <ChatMessageBubble key={msg.id} message={msg} />)
              )}

              {sending && (
                <div className="rounded-xl border border-indigo-500/30 bg-indigo-950/20 p-4">
                  <LoadingSpinner label="Retrieving chunks and generating grounded answer..." />
                </div>
              )}
            </div>

            <form
              onSubmit={handleSubmit}
              className="mt-6 space-y-3 border-t border-slate-800 pt-4"
            >
              <div className="flex flex-wrap items-center gap-3 text-xs">
                <label className="flex items-center gap-2 text-slate-300">
                  <span>Search mode:</span>
                  <select
                    aria-label="Search mode"
                    value={mode}
                    onChange={(e) => setMode(e.target.value)}
                    disabled={sending}
                    className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-100"
                  >
                    <option value="hybrid">Hybrid (Dense + Sparse)</option>
                    <option value="dense">Dense semantic</option>
                    <option value="sparse">Sparse keyword</option>
                  </select>
                </label>

                <label className="flex items-center gap-2 text-slate-300">
                  <span>Language filter:</span>
                  <input
                    type="text"
                    aria-label="Language filter"
                    placeholder="e.g. python"
                    value={languageFilter}
                    onChange={(e) => setLanguageFilter(e.target.value)}
                    disabled={sending}
                    className="w-32 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-100 placeholder-slate-500"
                  />
                </label>
              </div>

              <div className="flex flex-col gap-3 sm:flex-row">
                <textarea
                  rows={2}
                  aria-label="Project question"
                  placeholder="Ask how authentication, parsing, or API endpoints are implemented in this project..."
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  disabled={sending}
                  className="flex-1 rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={sending}
                  className="rounded-xl bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-60 transition sm:self-end"
                >
                  {sending ? 'Thinking...' : 'Ask Assistant'}
                </button>
              </div>
            </form>
          </section>
        </div>
      </div>
    </AppLayout>
  );
}
