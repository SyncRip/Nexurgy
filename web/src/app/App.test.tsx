// @vitest-environment jsdom
// First-minutes F5 (AC29): `/` opened with a stored token goes to the assistant before the landing page renders, also
// while the token is still being checked; without a token, or through the shell's in-app "Back to home" link, `/` is
// the landing page. The real App (hash router, AuthProvider, RequireAuth); the shell and its pages are stubs.
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { act } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import type { User } from '../api/types';
import { TOKEN_STORAGE_KEY } from '../auth/AuthProvider';
import { LANG_STORAGE_KEY } from '../i18n/core';
import { App } from './App';

const api = vi.hoisted(() => ({ getMe: vi.fn() }));
vi.mock('../api/endpoints', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api/endpoints')>(),
  getMe: api.getMe,
}));

// The landing page (motion and the 3D hero) as a stub that counts its renders.
const landing = vi.hoisted(() => ({ renders: 0 }));
vi.mock('../pages/Home', async () => {
  const { createElement } = await import('react');
  return {
    default: function HomeStub() {
      landing.renders += 1;
      return createElement('main', { 'data-testid': 'landing' }, 'landing page');
    },
  };
});

// The shell keeps only its outlet; the pages are the assistant and one with the shell's home link (`paths.home()`).
vi.mock('../components/shell/AppShell', async () => {
  const { createElement } = await import('react');
  const { Outlet } = await import('react-router-dom');
  return { AppShell: () => createElement(Outlet) };
});
vi.mock('./routes', async () => {
  const { createElement } = await import('react');
  const { Link } = await import('react-router-dom');
  const { paths } = await import('./nav');
  return {
    SHELL_ROUTES: [
      { path: '/assistant', element: createElement('p', null, 'assistant page') },
      { path: '/home', element: createElement(Link, { to: paths.home() }, 'Back to home') },
    ],
  };
});

const USER: User = { id: '00000000-0000-4000-8000-000000000001', email: 'eng@example.com', name: 'Eng', is_admin: false };

/** A fresh page load at `hash` (no router state, as a typed URL), with or without a stored token. */
function open(hash: string, token: string | null) {
  window.history.replaceState(null, '', `/${hash}`);
  localStorage.setItem(LANG_STORAGE_KEY, 'en');
  if (token) localStorage.setItem(TOKEN_STORAGE_KEY, token);
  return render(<App />);
}

beforeEach(() => {
  landing.renders = 0;
  api.getMe.mockReset();
  localStorage.clear();
});

afterEach(() => {
  localStorage.clear();
  window.history.replaceState(null, '', '/');
});

describe('the landing route with a stored token (F5)', () => {
  it.each(['', '#/'])('opens the assistant while the token is checked, with no landing frame (url "/%s")', async (hash) => {
    api.getMe.mockReturnValue(new Promise<User>(() => {}));
    open(hash, 'stored-token');
    await waitFor(() => expect(window.location.hash).toBe('#/assistant'));
    // The signed-in shell's session check, never the landing page or its blank fallback.
    expect(screen.getAllByText('Checking your session…').length).toBeGreaterThan(0);
    expect(landing.renders).toBe(0);
    expect(screen.queryByTestId('landing')).toBeNull();
    expect(document.querySelector('.home')).toBeNull();
  });

  it('opens the assistant for a session the API accepts', async () => {
    api.getMe.mockResolvedValue(USER);
    open('', 'stored-token');
    expect(await screen.findByText('assistant page')).toBeTruthy();
    expect(window.location.hash).toBe('#/assistant');
    expect(api.getMe).toHaveBeenCalledTimes(1);
    expect(landing.renders).toBe(0);
  });

  it('keeps the shell\'s "Back to home" link on the landing page for a signed-in person', async () => {
    api.getMe.mockResolvedValue(USER);
    open('#/home', 'stored-token');
    await userEvent.click(await screen.findByRole('link', { name: 'Back to home' }));
    expect(await screen.findByTestId('landing')).toBeTruthy();
    expect(window.location.hash).toBe('#/');
  });

  it('shows the landing page at a typed "/" while the API cannot check the session', async () => {
    api.getMe.mockRejectedValue(new ApiError(0, 'network', 'network request failed'));
    open('#/home', 'stored-token');
    expect(await screen.findByText('Can’t reach the Nexurgy API')).toBeTruthy();
    // A typed URL: a new entry with no router state.
    act(() => {
      window.history.pushState(null, '', '/#/');
      window.dispatchEvent(new PopStateEvent('popstate', { state: null }));
    });
    expect(await screen.findByTestId('landing')).toBeTruthy();
    expect(window.location.hash).toBe('#/');
  });
});

describe('the landing route without a token', () => {
  it('shows the landing page and checks no session', async () => {
    open('', null);
    expect(await screen.findByTestId('landing')).toBeTruthy();
    expect(window.location.hash).toBe('');
    expect(api.getMe).not.toHaveBeenCalled();
  });
});
