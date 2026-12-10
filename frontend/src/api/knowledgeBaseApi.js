import { httpClient } from './httpClient';

export const knowledgeBaseApi = {
  async getRepositoryIndexStatus(repoId) {
    const response = await httpClient.get(`/knowledge-base/repositories/${repoId}/index-status/`);
    return response.data;
  },

  async indexRepository(repoId) {
    const response = await httpClient.post(`/knowledge-base/repositories/${repoId}/index/`, {
      background: true,
    });
    return response.data;
  },

  async listRepositoryChunks(repoId, params = {}) {
    const response = await httpClient.get(`/knowledge-base/repositories/${repoId}/chunks/`, {
      params,
    });
    return response.data.chunks || [];
  },
};
