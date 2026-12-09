const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function isValidEmail(email) {
  return EMAIL_REGEX.test(String(email || '').trim());
}

export function validateLoginForm({ email, password }) {
  const errors = {};
  if (!isValidEmail(email)) {
    errors.email = 'Enter a valid email address.';
  }
  if (!password) {
    errors.password = 'Password is required.';
  }
  return errors;
}

export function validateRegisterForm({
  full_name: fullName,
  email,
  password,
  password_confirm: passwordConfirm,
}) {
  const errors = {};
  if (!fullName || fullName.trim().length < 2) {
    errors.full_name = 'Full name must be at least 2 characters.';
  }
  if (!isValidEmail(email)) {
    errors.email = 'Enter a valid email address.';
  }
  if (!password || password.length < 8) {
    errors.password = 'Password must be at least 8 characters.';
  }
  if (password !== passwordConfirm) {
    errors.password_confirm = 'Passwords do not match.';
  }
  return errors;
}

export function validateForgotPasswordForm({ email }) {
  const errors = {};
  if (!isValidEmail(email)) {
    errors.email = 'Enter a valid email address.';
  }
  return errors;
}

export function validateResetPasswordForm({
  new_password: newPassword,
  new_password_confirm: newPasswordConfirm,
}) {
  const errors = {};
  if (!newPassword || newPassword.length < 8) {
    errors.new_password = 'Password must be at least 8 characters.';
  }
  if (newPassword !== newPasswordConfirm) {
    errors.new_password_confirm = 'Passwords do not match.';
  }
  return errors;
}

export function validateChangePasswordForm({
  current_password: currentPassword,
  new_password: newPassword,
  new_password_confirm: newPasswordConfirm,
}) {
  const errors = {};
  if (!currentPassword) {
    errors.current_password = 'Current password is required.';
  }
  if (!newPassword || newPassword.length < 8) {
    errors.new_password = 'New password must be at least 8 characters.';
  }
  if (newPassword !== newPasswordConfirm) {
    errors.new_password_confirm = 'New passwords do not match.';
  }
  return errors;
}

export function validateProfileForm({ full_name: fullName }) {
  const errors = {};
  if (!fullName || fullName.trim().length < 2) {
    errors.full_name = 'Full name must be at least 2 characters.';
  }
  return errors;
}

export function validateOrganizationForm({ name, slug }) {
  const errors = {};
  if (!name || name.trim().length < 2) {
    errors.name = 'Organization name must be at least 2 characters.';
  }
  if (slug && slug.trim() && !/^[a-z0-9-]+$/.test(slug.trim())) {
    errors.slug = 'Slug may only contain lowercase letters, numbers, and hyphens.';
  }
  return errors;
}

export function validateMemberInviteForm({ email, role }) {
  const errors = {};
  if (!isValidEmail(email)) {
    errors.email = 'Enter a valid member email address.';
  }
  if (!role) {
    errors.role = 'Role is required.';
  }
  return errors;
}

export function validateProjectForm({ name }) {
  const errors = {};
  if (!name || name.trim().length < 2) {
    errors.name = 'Project name must be at least 2 characters.';
  }
  return errors;
}

export function validateRepositoryUrlForm({ repository_url: repositoryUrl }) {
  const errors = {};
  const trimmed = String(repositoryUrl || '').trim();
  if (!trimmed) {
    errors.repository_url = 'Repository URL is required.';
    return errors;
  }

  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    const parts = parsed.pathname.split('/').filter(Boolean);
    if (
      (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') ||
      (host !== 'github.com' && host !== 'www.github.com') ||
      parts.length !== 2
    ) {
      errors.repository_url =
        'Enter a valid GitHub repository URL (https://github.com/owner/repo).';
    }
  } catch {
    errors.repository_url =
      'Enter a valid GitHub repository URL (https://github.com/owner/repo).';
  }
  return errors;
}

export function extractApiError(error) {
  const apiError = error?.response?.data?.error;
  if (!apiError) {
    return {
      message: error?.message || 'An unexpected error occurred.',
      fieldErrors: {},
    };
  }

  const fieldErrors = {};
  if (apiError.details && typeof apiError.details === 'object' && !Array.isArray(apiError.details)) {
    for (const [key, value] of Object.entries(apiError.details)) {
      if (Array.isArray(value) && value.length > 0) {
        fieldErrors[key] = String(value[0]);
      } else if (typeof value === 'string') {
        fieldErrors[key] = value;
      }
    }
  }

  return {
    message: apiError.message || 'Request failed.',
    fieldErrors,
  };
}
