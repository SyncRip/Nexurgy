// @vitest-environment jsdom
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ThemeProvider } from '../../prefs/ThemeProvider';
import { ToastProvider } from '../../components/ui/Toast';
import { PersonalSettings } from './PersonalSettings';

const mocks = vi.hoisted(() => ({
  changePassword: vi.fn(),
  getPreferences: vi.fn(),
  updatePreferences: vi.fn(),
  logout: vi.fn(),
}));

vi.mock('../../api/endpoints', () => ({ changePassword: mocks.changePassword }));
vi.mock('../../api/settings', () => ({
  getPreferences: mocks.getPreferences,
  updatePreferences: mocks.updatePreferences,
}));
vi.mock('../../auth/AuthProvider', () => ({
  useAuth: () => ({ logout: mocks.logout }),
  useUser: () => ({ id: 'user-1' }),
}));
vi.mock('../../hooks/useResource', () => ({
  useResource: () => ({
    data: { ai_autonomy: 'auto', version: 1 },
    error: null,
    loading: false,
    initial: false,
    reload: vi.fn(),
    setData: vi.fn(),
  }),
}));

function LocationProbe() {
  return <output data-testid="location">{useLocation().pathname}</output>;
}

function renderSettings() {
  localStorage.setItem('partroute.lang', 'en');
  return render(
    <MemoryRouter initialEntries={['/settings']}>
      <I18nProvider>
        <ThemeProvider>
          <ToastProvider>
            <PersonalSettings />
            <LocationProbe />
          </ToastProvider>
        </ThemeProvider>
      </I18nProvider>
    </MemoryRouter>,
  );
}

describe('PersonalSettings password change', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.changePassword.mockResolvedValue(undefined);
    mocks.logout.mockResolvedValue(undefined);
  });

  it('validates the confirmation before sending the request', async () => {
    const user = userEvent.setup();
    renderSettings();

    await user.type(screen.getByLabelText('Current password'), 'old-password');
    await user.type(screen.getByLabelText('New password'), 'new-password');
    await user.type(screen.getByLabelText('Confirm new password'), 'different-password');
    await user.click(screen.getByRole('button', { name: 'Change password' }));

    expect(screen.getByText('The new passwords do not match.')).toBeTruthy();
    expect(mocks.changePassword).not.toHaveBeenCalled();
  });

  it('clears the form, clears the local session and routes to login after success', async () => {
    const user = userEvent.setup();
    let finishLogout!: () => void;
    mocks.logout.mockImplementation(() => new Promise<void>((resolve) => { finishLogout = resolve; }));
    renderSettings();

    await user.type(screen.getByLabelText('Current password'), 'old-password');
    await user.type(screen.getByLabelText('New password'), 'new-password');
    await user.type(screen.getByLabelText('Confirm new password'), 'new-password');
    await user.click(screen.getByRole('button', { name: 'Change password' }));

    await waitFor(() => expect(mocks.changePassword).toHaveBeenCalledWith({
      current_password: 'old-password',
      new_password: 'new-password',
      confirm_password: 'new-password',
    }));
    expect((screen.getByLabelText('Current password') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('New password') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Confirm new password') as HTMLInputElement).value).toBe('');
    expect(mocks.logout).toHaveBeenCalledWith('password_changed');

    finishLogout();
    await waitFor(() => expect(screen.getByTestId('location').textContent).toBe('/login'));
  });

  it('shows translated API errors and keeps the form available', async () => {
    const user = userEvent.setup();
    mocks.changePassword.mockRejectedValue(new ApiError(400, 'current_password_incorrect', 'incorrect'));
    renderSettings();

    await user.type(screen.getByLabelText('Current password'), 'wrong-password');
    await user.type(screen.getByLabelText('New password'), 'new-password');
    await user.type(screen.getByLabelText('Confirm new password'), 'new-password');
    await user.click(screen.getByRole('button', { name: 'Change password' }));

    expect(await screen.findByText('The current password is incorrect.')).toBeTruthy();
    expect(mocks.logout).not.toHaveBeenCalled();
  });
});
