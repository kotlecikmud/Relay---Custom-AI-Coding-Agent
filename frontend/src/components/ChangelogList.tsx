import React from 'react';
import { useI18n } from '../i18n';
import type { TranslationKey } from '../i18n';
import type { ChangelogEntry } from '../types/updates';

const TYPE_STYLE: Record<string, string> = {
  added: 'bg-emerald-500/15 text-emerald-300',
  changed: 'bg-sky-500/15 text-sky-300',
  fixed: 'bg-amber-500/15 text-amber-300',
  removed: 'bg-red-500/15 text-red-300',
  security: 'bg-fuchsia-500/15 text-fuchsia-300',
};

/** Changelog entries in the user's language (falls back to English when a Polish line is missing). */
export const ChangelogList: React.FC<{ entries: ChangelogEntry[] }> = ({ entries }) => {
  const { t, pick, formatDate } = useI18n();
  return (
    <div className="space-y-5">
      {entries.map((e) => (
        <div key={e.version}>
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-sm font-semibold text-indigo-300">{e.version}</span>
            {e.date && <span className="text-xs text-slate-500">{formatDate(e.date).split(',')[0]}</span>}
          </div>
          {e.title && <p className="text-sm text-slate-200 font-medium mt-0.5">{pick(e.title)}</p>}
          <ul className="mt-2 space-y-1.5">
            {e.changes.map((c, i) => (
              <li key={i} className="flex gap-2 text-sm text-slate-300">
                <span className={`shrink-0 h-5 mt-0.5 px-1.5 rounded text-[10px] font-semibold uppercase leading-5 ${TYPE_STYLE[c.type] || ''}`}>
                  {t(`wn.type.${c.type}` as TranslationKey)}
                </span>
                <span>{pick(c)}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
};
