import { httpClient } from './httpClient';

export const ingestionApi = {
  async getGitHubConnection() {
    const response = await httpClient.get('/ingestion/github/connection/');
    return response.data.connection;
  },

  async connectGitHubToken(accessToken) {
    const response = await httpClient.post('/ingestion/github/token/', {
      access_token: accessToken,
    });
    return response.data.connection;
  },

  async disconnectGitHub() {
    const response = await httpClient.delete('/ingestion/github/connection/');
    return response.data;
  },

  async getGitHubOAuthAuthorizeUrl() {
    const response = await httpClient.get('/ingestion/github/oauth/authorize/');
    return response.data.authorize_url;
  },

  async listProjectRepositories(projectId) {
    const response = await httpClient.get(`/projects/${projectId}/repositories/`);
    return response.data.repositories || [];
  },

  async connectRepository(projectId, repositoryUrl) {
    const response = await httpClient.post(`/projects/${projectId}/repositories/`, {
      repository_url: repositoryUrl,
      background: true,
    });
    return response.data.repository;
  },

  async getRepository(repoId) {
    const response = await httpClient.get(`/repositories/${repoId}/`);
    return response.data.repository;
  },

  async syncRepository(repoId) {
    const response = await httpClient.post(`/repositories/${repoId}/sync/`, {
      background: true,
    });
    return response.data.repository;
  },

  async deleteRepository(repoId) {
    const response = await httpClient.delete(`/repositories/${repoId}/`);
    return response.data;
  },

  async listRepositoryFiles(repoId, params = {}) {
    const response = await httpClient.get(`/repositories/${repoId}/files/`, {
      params,
    });
    return response.data.files || [];
  },

  async getSourceFileContent(repoId, fileId) {
    const response = await httpClient.get(
      `/repositories/${repoId}/files/${fileId}/content/`
    );
    return response.data;
  },
};
