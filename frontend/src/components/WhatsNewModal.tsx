import React, { useEffect, useState } from 'react';
import { Sparkles, X } from 'lucide-react';
import { api } from '../services/api';
import { useI18n } from '../i18n';
import type { WhatsNew } from '../types/updates';
import { ChangelogList } from './ChangelogList';
import { useUpdateStore } from '../stores/useUpdateStore';

/** Shown once after an update (or first start): the entries of CHANGELOG.json newer than the last acknowledged version. */
export const WhatsNewModal: React.FC = () => {
  const { t } = useI18n();
  const refresh = useUpdateStore((s) => s.refresh);
  const [data, setData] = useState<WhatsNew | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.getWhatsNew().then((d) => { if (!cancelled && d.show) setData(d); }).catch(() => undefined);
    return () => { cancelled = true; };
  }, []);

  if (!data) return null;
  const close = async () => {
    setData(null);
    try { await api.ackWhatsNew(); } catch { /* shown again next time */ }
    void refresh();
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" role="dialog" aria-modal="true">
      <div className="bg-slate-900 border border-slate-700 rounded-2xl shadow-2xl w-full max-w-xl max-h-[85vh] flex flex-col">
        <div className="flex items-start justify-between gap-4 p-5 border-b border-slate-800">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-indigo-600/20 text-indigo-300 flex items-center justify-center"><Sparkles className="w-5 h-5" /></div>
            <div>
              <h2 className="text-lg font-semibold text-slate-100">
                {data.first_run ? t('wn.title.first', { version: data.to_version }) : t('wn.title.updated', { version: data.to_version })}
              </h2>
              {data.from_version && <p className="text-xs text-slate-500">{t('wn.from', { version: data.from_version })}</p>}
            </div>
          </div>
          <button onClick={close} className="text-slate-500 hover:text-white" aria-label={t('wn.close')}><X className="w-5 h-5" /></button>
        </div>
        <div className="p-5 overflow-y-auto"><ChangelogList entries={data.entries} /></div>
        <div className="p-4 border-t border-slate-800 flex justify-end">
          <button onClick={close} className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium">{t('wn.close')}</button>
        </div>
      </div>
    </div>
  );
};
