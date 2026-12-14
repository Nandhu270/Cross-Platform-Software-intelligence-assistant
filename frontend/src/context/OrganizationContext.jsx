import { createContext, useCallback, useEffect, useMemo, useState } from 'react';
import { organizationApi } from '../api/organizationApi';
import { useAuth } from '../hooks/useAuth';
import { extractApiError } from '../utils/validators';

export const OrganizationContext = createContext(null);

const ACTIVE_ORG_STORAGE_KEY = 'gridlink.activeOrganizationId';

export function OrganizationProvider({ children }) {
  const { isAuthenticated } = useAuth();
  const [organizations, setOrganizations] = useState([]);
  const [archivedOrganizations, setArchivedOrganizations] = useState([]);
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
      setArchivedOrganizations([]);
      persistActiveOrgId('');
      return [];
    }

    setIsLoadingOrgs(true);
    setOrgError('');
    try {
      const [list, archivedList] = await Promise.all([
        organizationApi.list(),
        typeof organizationApi.listArchived === 'function'
          ? organizationApi.listArchived().catch(() => [])
          : Promise.resolve([]),
      ]);
      setOrganizations(list);
      setArchivedOrganizations(archivedList || []);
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
      setArchivedOrganizations([]);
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
      const archivedOrg = organizations.find((org) => org.id === orgId);
      setOrganizations((prev) => {
        const remaining = prev.filter((org) => org.id !== orgId);
        persistActiveOrgId(remaining[0]?.id || '');
        return remaining;
      });
      if (archivedOrg) {
        setArchivedOrganizations((prev) => [
          { ...archivedOrg, is_archived: true },
          ...prev.filter((org) => org.id !== orgId),
        ]);
      } else {
        refreshOrganizations();
      }
    },
    [organizations, persistActiveOrgId, refreshOrganizations]
  );

  const unarchiveOrganization = useCallback(
    async (orgId) => {
      const restored = await organizationApi.unarchive(orgId);
      setArchivedOrganizations((prev) => prev.filter((org) => org.id !== orgId));
      setOrganizations((prev) => [...prev.filter((org) => org.id !== orgId), restored]);
      if (!activeOrgId) {
        persistActiveOrgId(restored.id);
      }
      return restored;
    },
    [activeOrgId, persistActiveOrgId]
  );

  const value = useMemo(
    () => ({
      organizations,
      archivedOrganizations,
      activeOrganization,
      activeRole: activeOrganization?.current_user_role || null,
      isLoadingOrgs,
      orgError,
      refreshOrganizations,
      switchOrganization,
      createOrganization,
      updateOrganization,
      archiveOrganization,
      unarchiveOrganization,
    }),
    [
      organizations,
      archivedOrganizations,
      activeOrganization,
      isLoadingOrgs,
      orgError,
      refreshOrganizations,
      switchOrganization,
      createOrganization,
      updateOrganization,
      archiveOrganization,
      unarchiveOrganization,
    ]
  );

  return (
    <OrganizationContext.Provider value={value}>
      {children}
    </OrganizationContext.Provider>
  );
}
