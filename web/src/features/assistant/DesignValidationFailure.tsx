import { useI18n } from '../../i18n/I18nProvider';
import { designValidationIssues } from './designValidation';

/** Preserve each failed attempt while explaining its recorded engineering causes in the selected language: a refused hard
 * constraint says why (`failed`), then the person's words, the field, its value and what the server read from them. */
export function DesignValidationFailure({ error }: { error: { code: string; details?: unknown } }) {
  const { t } = useI18n();
  const diagnostic = designValidationIssues(error);
  if (!diagnostic) return null;
  const { issues, truncated } = diagnostic;
  return (
    <div className="as-design-failure">
      {issues.length === 0 ? <p className="as-step-err">{t('as.designFailure.summary')} <code className="error-code">{error.code}</code></p>
        : <ul className="as-design-issues" aria-label={t('as.designFailure.causes')}>
          {issues.map((issue, index) => (
            <li key={`${index}.${issue.code}`}>
              <p className="as-step-err">{issue.failed ? t(`as.designFailure.failed.${issue.failed}`) : t(`as.designFailure.reason.${issue.reason}`)}</p>
              {issue.context.length > 0 && <p className="as-design-issue-context small">
                {issue.context.map(({ field, value }) => `${t(`as.designFailure.field.${field}`)}: ${value}`).join(' · ')}
              </p>}
            </li>
          ))}
        </ul>}
      {issues.length > 0 && <details className="as-design-diagnostics">
        <summary>{t('as.designFailure.details')}</summary>
        <ul>
          {issues.map((issue, index) => <li key={`${index}.${issue.code}`}>
            <code className="error-code">{issue.code}</code>
            {issue.reason === 'unknown' && issue.message && <p>{issue.message}</p>}
          </li>)}
        </ul>
      </details>}
      {truncated && <p className="faint small">{t('as.designFailure.truncated')}</p>}
    </div>
  );
}
