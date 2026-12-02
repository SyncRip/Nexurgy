import { lazy, Suspense } from 'react';
import { HashRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { AuthProvider, useAuth } from '../auth/AuthProvider';
import { RequireAuth } from '../auth/RequireAuth';
import { AppShell } from '../components/shell/AppShell';
import { SkeletonRows } from '../components/ui/States';
import { ToastProvider } from '../components/ui/Toast';
import { I18nProvider } from '../i18n/I18nProvider';
import Login from '../pages/Login';
import { ThemeProvider } from '../prefs/ThemeProvider';
import { FeatureGate } from '../features/capabilities/FeatureGate';
import { routeFeature } from './featureAccess';
import { paths } from './nav';
import type { ReactNode } from 'react';
import { SHELL_ROUTES } from './routes';

// The public homepage pulls in motion and the 3D hero; keep both out of the app bundle.
const Home = lazy(() => import('../pages/Home'));

function FeatureRoute({ children }: { children: ReactNode }) {
  const { pathname, search } = useLocation();
  const feature = routeFeature(pathname, search);
  return feature ? <FeatureGate feature={feature}>{children}</FeatureGate> : children;
}

/**
 * `/` (first-minutes F5, AC29). Opened with a stored token, `/` goes straight to the assistant: `AuthProvider` starts
 * at `loading` from storage on its first render, so the landing page never paints and its chunk is not fetched. Only
 * where the app did not navigate (`key` 'default': a page load, a typed URL): the shell's "Back to home" link still
 * opens the landing page, as does a session the API could not check (`unreachable`).
 */
function LandingRoute() {
  const { status } = useAuth();
  const { key } = useLocation();
  if (key === 'default' && (status === 'loading' || status === 'signed_in')) return <Navigate to={paths.assistant()} replace />;
  return (
    <Suspense fallback={<div className="home" />}>
      <Home />
    </Suspense>
  );
}

function PageFallback() {
  return (
    <div className="page">
      <SkeletonRows />
    </div>
  );
}

/**
 * Provider order: preferences first (theme, language) so every screen —
 * including the login page and full-page states — is themed and translated.
 * Nothing in the tree is keyed by language: switching it keeps route state,
 * open dialogs and unsaved drafts.
 */
export function App() {
  return (
    <ThemeProvider>
      <I18nProvider>
        <ToastProvider>
          <AuthProvider>
            <HashRouter>
              <Routes>
                <Route path="/" element={<LandingRoute />} />
                <Route path="/login" element={<Login />} />
                <Route
                  element={
                    <RequireAuth>
                      <AppShell />
                    </RequireAuth>
                  }
                >
                  {SHELL_ROUTES.map((r) => (
                    <Route key={r.path} path={r.path} element={<Suspense fallback={<PageFallback />}><FeatureRoute>{r.element}</FeatureRoute></Suspense>} />
                  ))}
                </Route>
              </Routes>
            </HashRouter>
          </AuthProvider>
        </ToastProvider>
      </I18nProvider>
    </ThemeProvider>
  );
}
