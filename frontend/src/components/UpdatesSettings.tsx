import React, { useEffect, useRef, useState } from 'react';
import { CheckCircle2, Download, Loader2, RefreshCw, ShieldCheck } from 'lucide-react';
import { api, UpdateApiError } from '../services/api';
import { useI18n } from '../i18n';
import { updateErrorText } from '../i18n/errors';
import type { TranslationKey } from '../i18n';
import { useUpdateStore } from '../stores/useUpdateStore';
import { ChangelogList } from './ChangelogList';

type Phase = 'idle' | 'checking' | 'installing' | 'restarting' | 'queued';

export const UpdatesSettings: React.FC = () => {
  const { t, formatDate } = useI18n();
  const { status, refresh, setStatus } = useUpdateStore();
  const [phase, setPhase] = useState<Phase>('idle');
  const [error, setError] = useState<string | null>(null);
  const [runningTasks, setRunningTasks] = useState<number | null>(null);
  const pollRef = useRef<number | null>(null);

  useEffect(() => { void refresh(); return () => { if (pollRef.current) window.clearInterval(pollRef.current); }; }, [refresh]);

  const check = status?.last_check;
  const available = !!(status?.enabled && check?.ok && check.update_available);

  const doCheck = async () => {
    setPhase('checking'); setError(null);
    try { await api.checkForUpdates(); await refresh(); }
    catch (e) { setError(updateErrorText(t, e as UpdateApiError)); }
    finally { setPhase('idle'); }
  };

  /** After the server was told to restart: wait until it answers again, then reload the page. */
  const waitForRestart = (target?: string) => {
    setPhase('restarting');
    let sawDown = false;
    const started = Date.now();
    pollRef.current = window.setInterval(async () => {
      try {
        const h = await api.getHealth();
        if (sawDown || h.version === target) { window.location.reload(); }
      } catch {
        sawDown = true;
      }
      if (Date.now() - started > 15 * 60 * 1000 && pollRef.current) { window.clearInterval(pollRef.current); setPhase('idle'); }
    }, 2000);
  };

  const install = async (force = false) => {
    setPhase('installing'); setError(null);
    try {
      const res = await api.installUpdate(check?.sha, force);
      if (res.restarting) waitForRestart(check?.latest);
      else { setPhase('queued'); await refresh(); }
    } catch (e) {
      const err = e as UpdateApiError;
      if (err.code === 'tasks_running') setRunningTasks(Number(err.info?.count ?? 1));
      else setError(updateErrorText(t, err));
      setPhase('idle');
    }
  };

  const toggleAuto = async (value: boolean) => {
    try { setStatus(await api.setUpdatePrefs({ auto_check: value })); } catch { /* keep old value */ }
  };

  if (!status) return <div className="text-sm text-slate-500 flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" /> …</div>;

  const knownReasons = ['dev_checkout', 'wrong_branch', 'not_git', 'git_missing', 'not_release'];
  const disabledText = status.disabled_reason
    ? t((knownReasons.includes(status.disabled_reason) ? `upd.disabled.${status.disabled_reason}` : 'upd.disabled.generic') as TranslationKey,
        { branch: status.branch, channel: status.channel })
    : '';

  return (
    <div className="space-y-6">
      <div className="rounded-2xl border border-slate-800 bg-slate-950 p-6 space-y-5">
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div>
            <h2 className="text-lg font-semibold">{t('upd.title')}</h2>
            <dl className="mt-2 text-sm grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
              <dt className="text-slate-500">{t('upd.installed')}</dt><dd className="font-mono text-slate-200">{status.current_version}</dd>
              <dt className="text-slate-500">{t('upd.channel')}</dt><dd className="font-mono text-slate-400">{status.repo} @ {status.channel}</dd>
              <dt className="text-slate-500">{t('upd.lastCheck')}</dt><dd className="text-slate-400">{check ? formatDate(check.checked_at) : t('upd.never')}</dd>
            </dl>
          </div>
          <button
            onClick={doCheck}
            disabled={phase !== 'idle' || !status.enabled}
            className="flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium bg-slate-900 border border-slate-800 text-slate-200 hover:bg-slate-800 disabled:opacity-40"
          >
            <RefreshCw className={`w-4 h-4 ${phase === 'checking' ? 'animate-spin' : ''}`} />
            {phase === 'checking' ? t('upd.checking') : t('upd.checkNow')}
          </button>
        </div>

        {!status.enabled && <p className="text-sm text-amber-300 bg-amber-950/30 border border-amber-800/40 rounded-xl p-3">{disabledText}</p>}
        {error && <p className="text-sm text-red-300 bg-red-950/40 border border-red-800/40 rounded-xl p-3">{error}</p>}
        {check && !check.ok && check.error && !error && (
          <p className="text-sm text-red-300 bg-red-950/40 border border-red-800/40 rounded-xl p-3">{updateErrorText(t, check.error)}</p>
        )}

        {status.enabled && check?.ok && !available && (
          <p className="text-sm text-emerald-300 flex items-center gap-2"><CheckCircle2 className="w-4 h-4" />{t('upd.upToDate')}</p>
        )}

        {available && check && (
          <div className="rounded-xl border border-indigo-700/40 bg-indigo-950/30 p-4 space-y-4">
            <div className="flex items-center justify-between gap-3 flex-wrap">
              <div>
                <p className="font-semibold text-indigo-100">{t('upd.available', { version: check.latest || '' })}</p>
                <p className="text-xs text-slate-400">
                  {check.released_at && t('upd.releasedAt', { date: formatDate(check.released_at) })}
                  {check.signature_verified && <span className="ml-2 inline-flex items-center gap-1 text-emerald-400"><ShieldCheck className="w-3 h-3" />{t('upd.verified')}</span>}
                </p>
              </div>
              {phase === 'idle' && runningTasks === null && (
                <button onClick={() => install(false)} className="flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium bg-indigo-600 hover:bg-indigo-500 text-white">
                  <Download className="w-4 h-4" />{t('upd.install')}
                </button>
              )}
            </div>
            {runningTasks !== null && (
              <div className="text-sm text-amber-200 bg-amber-950/30 border border-amber-800/40 rounded-xl p-3 flex items-center justify-between gap-3 flex-wrap">
                <span>{t('upd.forceTasks', { count: runningTasks })}</span>
                <button onClick={() => { setRunningTasks(null); void install(true); }} className="px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-medium">{t('upd.installAnyway')}</button>
              </div>
            )}
            {(phase === 'installing' || phase === 'restarting') && (
              <p className="text-sm text-slate-300 flex items-start gap-2"><Loader2 className="w-4 h-4 animate-spin mt-0.5 shrink-0" />
                {phase === 'installing' ? t('upd.installing') : t('upd.installingHint')}</p>
            )}
            {phase === 'queued' && <p className="text-sm text-amber-200">{t('upd.manualRestart')}</p>}
            {check.notes && check.notes.length > 0 && (
              <div>
                <h3 className="text-xs uppercase tracking-wider text-slate-500 mb-2">{t('upd.whatsNewInRelease')}</h3>
                <ChangelogList entries={check.notes} />
              </div>
            )}
          </div>
        )}

        <p className="text-xs text-slate-500 flex items-start gap-2"><ShieldCheck className="w-4 h-4 shrink-0 text-slate-600" />{t('upd.safety')}</p>

        <label className="flex items-start gap-3 text-sm cursor-pointer">
          <input type="checkbox" className="mt-1" checked={status.auto_check} onChange={(e) => void toggleAuto(e.target.checked)} />
          <span><span className="text-slate-200">{t('upd.autoCheck')}</span><br /><span className="text-xs text-slate-500">{t('upd.autoCheckHint')}</span></span>
        </label>
      </div>

    </div>
  );
};
