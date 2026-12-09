import axios from 'axios';
import { appConfig } from '../config/env';

let inMemoryAccessToken = null;
let inMemoryCsrfToken = null;
let unauthorizedHandler = null;
let refreshPromise = null;

const MUTATING_METHODS = new Set(['post', 'put', 'patch', 'delete']);
const SKIP_REFRESH_PATHS = [
  '/auth/login/',
  '/auth/register/',
  '/auth/refresh/',
  '/auth/logout/',
  '/auth/forgot-password/',
  '/auth/reset-password/',
];

export function setAccessToken(token) {
  inMemoryAccessToken = token || null;
}

export function getAccessToken() {
  return inMemoryAccessToken;
}

export function clearAccessToken() {
  inMemoryAccessToken = null;
}

export function setCsrfToken(token) {
  inMemoryCsrfToken = token || null;
}

export function registerUnauthorizedHandler(handler) {
  unauthorizedHandler = handler;
}

function readCsrfCookie() {
  if (typeof document === 'undefined' || !document.cookie) {
    return null;
  }
  const match = document.cookie
    .split('; ')
    .find((row) => row.startsWith('csrftoken='));
  return match ? decodeURIComponent(match.split('=')[1]) : null;
}

function resolveCsrfToken() {
  return inMemoryCsrfToken || readCsrfCookie();
}

function shouldSkipRefresh(url = '') {
  return SKIP_REFRESH_PATHS.some((path) => url.includes(path));
}

export const httpClient = axios.create({
  baseURL: appConfig.apiBaseUrl,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

export const refreshClient = axios.create({
  baseURL: appConfig.apiBaseUrl,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

httpClient.interceptors.request.use((config) => {
  if (inMemoryAccessToken && !shouldSkipRefresh(config.url)) {
    config.headers.Authorization = `Bearer ${inMemoryAccessToken}`;
  }

  const method = (config.method || '').toLowerCase();
  if (MUTATING_METHODS.has(method)) {
    const csrfToken = resolveCsrfToken();
    if (csrfToken) {
      config.headers['X-CSRFToken'] = csrfToken;
    }
  }

  return config;
});

refreshClient.interceptors.request.use((config) => {
  const csrfToken = resolveCsrfToken();
  if (csrfToken) {
    config.headers['X-CSRFToken'] = csrfToken;
  }
  return config;
});

export async function performTokenRefresh() {
  if (!refreshPromise) {
    refreshPromise = refreshClient
      .post('/auth/refresh/')
      .then((response) => {
        const { access, csrf_token: csrfToken } = response.data || {};
        setAccessToken(access);
        if (csrfToken) {
          setCsrfToken(csrfToken);
        }
        return response.data;
      })
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
}

httpClient.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;
    const status = error.response?.status;

    if (
      status !== 401 ||
      !originalRequest ||
      originalRequest._retry ||
      shouldSkipRefresh(originalRequest.url)
    ) {
      return Promise.reject(error);
    }

    originalRequest._retry = true;

    try {
      const refreshed = await performTokenRefresh();
      if (refreshed?.access) {
        originalRequest.headers.Authorization = `Bearer ${refreshed.access}`;
      }
      return httpClient(originalRequest);
    } catch (refreshError) {
      clearAccessToken();
      if (typeof unauthorizedHandler === 'function') {
        unauthorizedHandler();
      }
      return Promise.reject(refreshError);
    }
  }
);
