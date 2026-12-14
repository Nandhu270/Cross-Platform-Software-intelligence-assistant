import { httpClient } from './httpClient';

export const projectApi = {
  async listByOrganization(orgId) {
    const response = await httpClient.get(`/organizations/${orgId}/projects/`);
    return response.data.projects || [];
  },

  async listArchivedByOrganization(orgId) {
    const response = await httpClient.get(`/organizations/${orgId}/projects/`, {
      params: { archived: 'only' },
    });
    return response.data.projects || [];
  },

  async create(orgId, payload) {
    const response = await httpClient.post(`/organizations/${orgId}/projects/`, payload);
    return response.data.project;
  },

  async get(projectId) {
    const response = await httpClient.get(`/projects/${projectId}/`);
    return response.data.project;
  },

  async update(projectId, payload) {
    const response = await httpClient.patch(`/projects/${projectId}/`, payload);
    return response.data.project;
  },

  async archive(projectId) {
    const response = await httpClient.delete(`/projects/${projectId}/`);
    return response.data;
  },

  async unarchive(projectId) {
    const response = await httpClient.post(`/projects/${projectId}/unarchive/`);
    return response.data.project;
  },
};
