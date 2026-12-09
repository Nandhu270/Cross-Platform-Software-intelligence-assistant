import { Navigate, Route, Routes } from 'react-router-dom';
import { GuestRoute } from '../components/routing/GuestRoute';
import { ProtectedRoute } from '../components/routing/ProtectedRoute';
import { ConnectRepositoryPage } from '../pages/ConnectRepositoryPage';
import { DashboardPage } from '../pages/DashboardPage';
import { ForgotPasswordPage } from '../pages/ForgotPasswordPage';
import { LoginPage } from '../pages/LoginPage';
import { OrganizationsPage } from '../pages/OrganizationsPage';
import { ProfilePage } from '../pages/ProfilePage';
import { ProjectChatPage } from '../pages/ProjectChatPage';
import { ProjectDetailPage } from '../pages/ProjectDetailPage';
import { ProjectsPage } from '../pages/ProjectsPage';
import { RegisterPage } from '../pages/RegisterPage';
import { RepositoryDetailPage } from '../pages/RepositoryDetailPage';
import { ResetPasswordPage } from '../pages/ResetPasswordPage';

export function AppRouter() {
  return (
    <Routes>
      <Route element={<GuestRoute />}>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/reset-password" element={<ResetPasswordPage />} />
      </Route>

      <Route element={<ProtectedRoute />}>
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/organizations" element={<OrganizationsPage />} />
        <Route path="/projects" element={<ProjectsPage />} />
        <Route path="/projects/:projectId" element={<ProjectDetailPage />} />
        <Route path="/projects/:projectId/chat" element={<ProjectChatPage />} />
        <Route
          path="/projects/:projectId/repositories"
          element={<ConnectRepositoryPage />}
        />
        <Route path="/repositories/:repoId" element={<RepositoryDetailPage />} />
        <Route path="/profile" element={<ProfilePage />} />
      </Route>

      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  );
}
