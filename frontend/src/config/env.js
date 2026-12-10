export const appConfig = {
  appName:
    import.meta.env.VITE_APP_NAME ||
    'Universal Context-Aware Software Intelligence Assistant',
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL || '/api',
  appEnv: import.meta.env.VITE_APP_ENV || 'development',
};
