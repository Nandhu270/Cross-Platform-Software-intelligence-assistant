import { httpClient } from './httpClient';

export const assistantApi = {
  async getHealth() {
    const response = await httpClient.get('/assistant/health/');
    return response.data;
  },

  async listConversations(projectId) {
    const response = await httpClient.get(`/assistant/projects/${projectId}/conversations/`);
    return response.data.conversations || [];
  },

  async getConversation(projectId, conversationId) {
    const response = await httpClient.get(
      `/assistant/projects/${projectId}/conversations/${conversationId}/`
    );
    return response.data;
  },

  async deleteConversation(projectId, conversationId) {
    const response = await httpClient.delete(
      `/assistant/projects/${projectId}/conversations/${conversationId}/`
    );
    return response.data;
  },

  async askQuestion(projectId, payload) {
    const response = await httpClient.post(`/assistant/projects/${projectId}/chat/`, payload);
    return response.data;
  },
};
