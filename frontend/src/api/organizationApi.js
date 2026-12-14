import { httpClient } from './httpClient';

export const organizationApi = {
  async list() {
    const response = await httpClient.get('/organizations/');
    return response.data.organizations || [];
  },

  async listArchived() {
    const response = await httpClient.get('/organizations/', {
      params: { archived: 'only' },
    });
    return response.data.organizations || [];
  },

  async create(payload) {
    const response = await httpClient.post('/organizations/', payload);
    return response.data.organization;
  },

  async get(orgId) {
    const response = await httpClient.get(`/organizations/${orgId}/`);
    return response.data.organization;
  },

  async update(orgId, payload) {
    const response = await httpClient.patch(`/organizations/${orgId}/`, payload);
    return response.data.organization;
  },

  async archive(orgId) {
    const response = await httpClient.delete(`/organizations/${orgId}/`);
    return response.data;
  },

  async unarchive(orgId) {
    const response = await httpClient.post(`/organizations/${orgId}/unarchive/`);
    return response.data.organization;
  },

  async listMembers(orgId) {
    const response = await httpClient.get(`/organizations/${orgId}/members/`);
    return response.data.memberships || [];
  },

  async addMember(orgId, payload) {
    const response = await httpClient.post(`/organizations/${orgId}/members/`, payload);
    return response.data.membership;
  },

  async updateMemberRole(orgId, membershipId, role) {
    const response = await httpClient.patch(
      `/organizations/${orgId}/members/${membershipId}/`,
      { role }
    );
    return response.data.membership;
  },

  async removeMember(orgId, membershipId) {
    const response = await httpClient.delete(
      `/organizations/${orgId}/members/${membershipId}/`
    );
    return response.data;
  },
};
