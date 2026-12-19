import { httpClient } from './httpClient';

export const jiraApi = {
  async listConnections() {
    const response = await httpClient.get('/ingestion/jira/connections/');
    return response.data.connections || [];
  },

  async saveConnection(payload) {
    const response = await httpClient.post('/ingestion/jira/connections/', payload);
    return response.data.connection;
  },

  async deleteConnection(connectionId) {
    const response = await httpClient.delete(`/ingestion/jira/connections/${connectionId}/`);
    return response.data;
  },

  async listProjectSources(projectId) {
    const response = await httpClient.get(`/projects/${projectId}/jira/sources/`);
    return response.data;
  },

  async syncProjectSource(projectId, payload) {
    const response = await httpClient.post(`/projects/${projectId}/jira/sources/`, payload);
    return response.data;
  },

  async resyncProjectSource(projectId, sourceId) {
    const response = await httpClient.post(
      `/projects/${projectId}/jira/sources/${sourceId}/sync/`
    );
    return response.data;
  },

  async deleteProjectSource(projectId, sourceId) {
    const response = await httpClient.delete(
      `/projects/${projectId}/jira/sources/${sourceId}/`
    );
    return response.data;
  },
};
