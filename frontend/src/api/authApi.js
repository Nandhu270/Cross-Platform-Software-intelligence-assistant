import {
  clearAccessToken,
  httpClient,
  performTokenRefresh,
  setAccessToken,
  setCsrfToken,
} from './httpClient';

function applyAuthTokens(data) {
  if (data?.access) {
    setAccessToken(data.access);
  }
  if (data?.csrf_token) {
    setCsrfToken(data.csrf_token);
  }
  return data;
}

export const authApi = {
  async fetchCsrf() {
    const response = await httpClient.get('/auth/csrf/');
    if (response.data?.csrf_token) {
      setCsrfToken(response.data.csrf_token);
    }
    return response.data;
  },

  async register(payload) {
    const response = await httpClient.post('/auth/register/', payload);
    return applyAuthTokens(response.data);
  },

  async login(payload) {
    const response = await httpClient.post('/auth/login/', payload);
    return applyAuthTokens(response.data);
  },

  async refresh() {
    const data = await performTokenRefresh();
    return applyAuthTokens(data);
  },

  async logout() {
    try {
      await httpClient.post('/auth/logout/');
    } finally {
      clearAccessToken();
    }
  },

  async getMe() {
    const response = await httpClient.get('/auth/me/');
    return response.data;
  },

  async updateMe(payload) {
    const response = await httpClient.patch('/auth/me/', payload);
    return response.data;
  },

  async changePassword(payload) {
    const response = await httpClient.post('/auth/change-password/', payload);
    return response.data;
  },

  async forgotPassword(payload) {
    const response = await httpClient.post('/auth/forgot-password/', payload);
    return response.data;
  },

  async resetPassword(payload) {
    const response = await httpClient.post('/auth/reset-password/', payload);
    return response.data;
  },
};
