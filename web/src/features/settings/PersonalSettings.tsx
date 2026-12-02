import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { changePassword } from '../../api/endpoints';
import { getPreferences,updatePreferences,type AccountPreferences } from '../../api/settings';
import { useAuth,useUser } from '../../auth/AuthProvider';
import { paths } from '../../app/nav';
import { LanguageToggle,ThemeSegmented } from '../../components/shell/Prefs';
import { Field } from '../../components/ui/Form';
import { ErrorNotice,SkeletonRows } from '../../components/ui/States';
import { useToast } from '../../components/ui/Toast';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';

export function PersonalSettings() {
  const { t } = useI18n();
  const user = useUser();
  const { logout } = useAuth();
  const navigate = useNavigate();
  const toast = useToast();
  const prefs = useResource((signal) => getPreferences({ signal }), [user.id]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [passwordTouched, setPasswordTouched] = useState(false);
  const [passwordBusy, setPasswordBusy] = useState(false);
  const [passwordError, setPasswordError] = useState<unknown>(null);
  const change = async (value: AccountPreferences['ai_autonomy']) => {
    if (!prefs.data) return;
    setBusy(true); setError(null);
    try { prefs.setData(await updatePreferences({ ai_autonomy: value, expected_version: prefs.data.version })); }
    catch (e) { setError(e); prefs.reload(); }
    finally { setBusy(false); }
  };
  const currentPasswordError = !currentPassword ? t('settings.password.required') : null;
  const newPasswordError = !newPassword ? t('settings.password.required') : null;
  const confirmPasswordError = !confirmPassword
    ? t('settings.password.required')
    : newPassword !== confirmPassword
      ? t('settings.password.mismatch')
      : null;
  const clearPasswordError = () => setPasswordError(null);
  const submitPassword = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setPasswordTouched(true);
    if (currentPasswordError || newPasswordError || confirmPasswordError) return;
    setPasswordBusy(true);
    setPasswordError(null);
    try {
      await changePassword({ current_password: currentPassword, new_password: newPassword, confirm_password: confirmPassword });
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      toast(t('settings.password.success'));
      await logout('password_changed');
      navigate(paths.login(), { replace: true });
    } catch (e) {
      setPasswordError(e);
    } finally {
      setPasswordBusy(false);
    }
  };
  return <section className="panel"><div className="panel-h"><h2>{t('core.settings.personal')}</h2></div><div className="panel-b stack">
    <div className="field"><span>{t('prefs.language')}</span><LanguageToggle /></div>
    <div className="field"><span>{t('prefs.theme')}</span><ThemeSegmented /></div>
    <p className="faint small">{t('prefs.storedLocally')}</p>
    {prefs.data ? <fieldset className="stack-sm"><legend>{t('core.autonomy.title')}</legend>{(['auto', 'step'] as const).map((value) => <label className="check" key={value}><input type="radio" name="account-autonomy" checked={prefs.data?.ai_autonomy === value} disabled={busy} onChange={() => void change(value)} />{t(`core.autonomy.${value}`)}</label>)}<p className="faint small">{t('core.autonomy.hint')}</p></fieldset> : !prefs.error && <SkeletonRows rows={2} />}
    <ErrorNotice error={error ?? prefs.error} onRetry={prefs.reload} />
    <fieldset className="stack-sm">
      <legend>{t('settings.password.title')}</legend>
      <p className="faint small">{t('settings.password.body')}</p>
      <form className="stack" noValidate onSubmit={(event) => void submitPassword(event)}>
        <Field label={t('settings.password.current')} error={passwordTouched ? currentPasswordError : null}>
          <input className="input" type="password" autoComplete="current-password" value={currentPassword} onChange={(event) => { setCurrentPassword(event.target.value); clearPasswordError(); }} disabled={passwordBusy} />
        </Field>
        <Field label={t('settings.password.new')} error={passwordTouched ? newPasswordError : null}>
          <input className="input" type="password" autoComplete="new-password" value={newPassword} onChange={(event) => { setNewPassword(event.target.value); clearPasswordError(); }} disabled={passwordBusy} />
        </Field>
        <Field label={t('settings.password.confirm')} error={passwordTouched ? confirmPasswordError : null}>
          <input className="input" type="password" autoComplete="new-password" value={confirmPassword} onChange={(event) => { setConfirmPassword(event.target.value); clearPasswordError(); }} disabled={passwordBusy} />
        </Field>
        <ErrorNotice error={passwordError} />
        <button type="submit" className="btn primary" disabled={passwordBusy}>
          {passwordBusy ? t('settings.password.submitting') : t('settings.password.submit')}
        </button>
      </form>
    </fieldset>
  </div></section>;
}
