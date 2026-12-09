import { createContext, useCallback, useEffect, useMemo, useState } from 'react';
import { organizationApi } from '../api/organizationApi';
import { useAuth } from '../hooks/useAuth';
import { extractApiError } from '../utils/validators';

export const OrganizationContext = createContext(null);

const ACTIVE_ORG_STORAGE_KEY = 'gridlink.activeOrganizationId';

export function OrganizationProvider({ children }) {
  const { isAuthenticated } = useAuth();
  const [organizations, setOrganizations] = useState([]);
  const [activeOrgId, setActiveOrgId] = useState(() => {
    try {
      return window.sessionStorage.getItem(ACTIVE_ORG_STORAGE_KEY) || '';
    } catch {
      return '';
    }
  });
  const [isLoadingOrgs, setIsLoadingOrgs] = useState(false);
  const [orgError, setOrgError] = useState('');

  const persistActiveOrgId = useCallback((orgId) => {
    setActiveOrgId(orgId || '');
    try {
      if (orgId) {
        window.sessionStorage.setItem(ACTIVE_ORG_STORAGE_KEY, orgId);
      } else {
        window.sessionStorage.removeItem(ACTIVE_ORG_STORAGE_KEY);
      }
    } catch {
      // Ignore storage failures in restricted environments.
    }
  }, []);

  const refreshOrganizations = useCallback(async () => {
    if (!isAuthenticated) {
      setOrganizations([]);
      persistActiveOrgId('');
      return [];
    }

    setIsLoadingOrgs(true);
    setOrgError('');
    try {
      const list = await organizationApi.list();
      setOrganizations(list);
      setActiveOrgId((currentId) => {
        const stillValid = list.some((org) => org.id === currentId);
        const resolvedId = stillValid ? currentId : list[0]?.id || '';
        try {
          if (resolvedId) {
            window.sessionStorage.setItem(ACTIVE_ORG_STORAGE_KEY, resolvedId);
          } else {
            window.sessionStorage.removeItem(ACTIVE_ORG_STORAGE_KEY);
          }
        } catch {
          // Ignore storage failures.
        }
        return resolvedId;
      });
      return list;
    } catch (error) {
      setOrgError(extractApiError(error).message);
      return [];
    } finally {
      setIsLoadingOrgs(false);
    }
  }, [isAuthenticated, persistActiveOrgId]);

  useEffect(() => {
    if (isAuthenticated) {
      refreshOrganizations();
    } else {
      setOrganizations([]);
      persistActiveOrgId('');
      setOrgError('');
    }
  }, [isAuthenticated, refreshOrganizations, persistActiveOrgId]);

  const activeOrganization = useMemo(
    () => organizations.find((org) => org.id === activeOrgId) || organizations[0] || null,
    [organizations, activeOrgId]
  );

  const switchOrganization = useCallback(
    (orgId) => {
      if (organizations.some((org) => org.id === orgId)) {
        persistActiveOrgId(orgId);
      }
    },
    [organizations, persistActiveOrgId]
  );

  const createOrganization = useCallback(
    async (payload) => {
      const created = await organizationApi.create(payload);
      setOrganizations((prev) => [...prev, created]);
      persistActiveOrgId(created.id);
      return created;
    },
    [persistActiveOrgId]
  );

  const updateOrganization = useCallback(async (orgId, payload) => {
    const updated = await organizationApi.update(orgId, payload);
    setOrganizations((prev) =>
      prev.map((org) => (org.id === orgId ? updated : org))
    );
    return updated;
  }, []);

  const archiveOrganization = useCallback(
    async (orgId) => {
      await organizationApi.archive(orgId);
      setOrganizations((prev) => {
        const remaining = prev.filter((org) => org.id !== orgId);
        persistActiveOrgId(remaining[0]?.id || '');
        return remaining;
      });
    },
    [persistActiveOrgId]
  );

  const value = useMemo(
    () => ({
      organizations,
      activeOrganization,
      activeRole: activeOrganization?.current_user_role || null,
      isLoadingOrgs,
      orgError,
      refreshOrganizations,
      switchOrganization,
      createOrganization,
      updateOrganization,
      archiveOrganization,
    }),
    [
      organizations,
      activeOrganization,
      isLoadingOrgs,
      orgError,
      refreshOrganizations,
      switchOrganization,
      createOrganization,
      updateOrganization,
      archiveOrganization,
    ]
  );

  return (
    <OrganizationContext.Provider value={value}>
      {children}
    </OrganizationContext.Provider>
  );
}
