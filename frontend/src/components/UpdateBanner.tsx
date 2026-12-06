import React from 'react';
import { AlertTriangle, ArrowUpCircle, X } from 'lucide-react';
import { useI18n } from '../i18n';
import { updateErrorText } from '../i18n/errors';
import { useUpdateStore } from '../stores/useUpdateStore';
import { api } from '../services/api';

/** Slim notification strip above the main view: new version available / update waiting for restart / last update failed. */
export const UpdateBanner: React.FC<{ onOpen: () => void }> = ({ onOpen }) => {
  const { t } = useI18n();
  const { status, dismissed, dismiss, refresh } = useUpdateStore();
  if (!status) return null;

  const result = status.last_result;
  if (result && result.status !== 'success') {
    const key = `result:${result.finished_at}`;
    if (dismissed !== key) {
      return (
        <div className="flex items-center gap-3 px-4 py-2 bg-red-950/60 border-b border-red-800/50 text-red-100 text-sm">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span className="flex-1">
            {t('upd.banner.failed', { version: result.to_version || '' })}
            {result.error && <span className="text-red-300/80"> {updateErrorText(t, result.error)}</span>}
          </span>
          <button
            className="text-red-300 hover:text-white"
            aria-label={t('upd.banner.dismiss')}
            onClick={() => { dismiss(key); void api.dismissUpdateResult().then(refresh); }}
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      );
    }
  }

  if (status.pending) {
    return (
      <div className="flex items-center gap-3 px-4 py-2 bg-amber-950/50 border-b border-amber-800/40 text-amber-100 text-sm">
        <ArrowUpCircle className="w-4 h-4 shrink-0" />
        <span className="flex-1">{t('upd.banner.pending', { version: status.pending.version })}</span>
      </div>
    );
  }

  const check = status.last_check;
  if (status.enabled && check?.ok && check.update_available && check.sha && dismissed !== check.sha) {
    return (
      <div className="flex items-center gap-3 px-4 py-2 bg-indigo-950/70 border-b border-indigo-700/40 text-indigo-100 text-sm">
        <ArrowUpCircle className="w-4 h-4 shrink-0 text-indigo-300" />
        <span className="flex-1">{t('upd.banner.available', { version: check.latest || '', current: check.current })}</span>
        <button onClick={onOpen} className="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium">{t('upd.banner.view')}</button>
        <button onClick={() => dismiss(check.sha!)} className="text-indigo-300 hover:text-white text-xs">{t('upd.banner.later')}</button>
      </div>
    );
  }
  return null;
};
