import React from 'react';
import { LOCALES, useI18n } from '../i18n';

/** Compact EN | PL toggle for the activity bar. */
export const LanguageSwitch: React.FC = () => {
  const { locale, setLocale, t } = useI18n();
  return (
    <div className="flex flex-col items-center gap-1" title={t('lang.switchTo')}>
      {LOCALES.map((l) => (
        <button
          key={l.id}
          onClick={() => setLocale(l.id)}
          aria-pressed={locale === l.id}
          className={`w-8 h-6 rounded text-[10px] font-bold tracking-wide transition-colors ${
            locale === l.id ? 'bg-indigo-600/30 text-indigo-300' : 'text-slate-500 hover:text-slate-300'
          }`}
        >
          {l.short}
        </button>
      ))}
    </div>
  );
};

/** Full-width variant for the Settings page. */
export const LanguageCard: React.FC = () => {
  const { locale, setLocale, t } = useI18n();
  return (
    <div className="rounded-2xl border border-slate-800 bg-slate-950 p-4 mb-6 flex items-center justify-between gap-4">
      <div>
        <h3 className="text-sm font-semibold text-slate-100">{t('settings.language.title')}</h3>
        <p className="text-xs text-slate-500 mt-1">{t('settings.language.hint')}</p>
      </div>
      <div className="flex gap-2">
        {LOCALES.map((l) => (
          <button
            key={l.id}
            onClick={() => setLocale(l.id)}
            className={`px-3 py-1.5 rounded-xl text-sm font-medium transition-colors ${
              locale === l.id ? 'bg-indigo-600 text-white' : 'bg-slate-900 text-slate-400 hover:text-white border border-slate-800'
            }`}
          >
            {l.label}
          </button>
        ))}
      </div>
    </div>
  );
};
