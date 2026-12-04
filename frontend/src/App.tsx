import React, { useEffect } from 'react';
import { useAppStore } from './stores/useAppStore';
import { api } from './services/api';
import { DashboardView } from './pages/DashboardView';
import { SettingsView } from './pages/SettingsView';
import { WorkspaceLayout } from './layouts/WorkspaceLayout';
import { LayoutDashboard, Code, Settings } from 'lucide-react';
import { useI18n } from './i18n';
import { LanguageSwitch } from './components/LanguageSwitch';
import { UpdateBanner } from './components/UpdateBanner';
import { WhatsNewModal } from './components/WhatsNewModal';
import { useUpdateStore } from './stores/useUpdateStore';

export const App: React.FC = () => {
  const theme = useAppStore((state) => state.theme);
  const { t, locale } = useI18n();
  const refreshUpdates = useUpdateStore((s) => s.refresh);
  const setSettingsTab = useUpdateStore((s) => s.setSettingsTab);
  useEffect(() => { document.documentElement.lang = locale; }, [locale]);
  // Update status is cheap (local): refresh on start and every 10 minutes; the server checks GitHub on its own schedule.
  useEffect(() => {
    void refreshUpdates();
    const id = window.setInterval(() => void refreshUpdates(), 10 * 60 * 1000);
    return () => window.clearInterval(id);
  }, [refreshUpdates]);
  useEffect(() => {
    document.body.className = `theme-${theme}`;
  }, [theme]);

  const {
    currentView,
    setCurrentView,
    setProjects,
    setProviderSettings,
    activeProject,
  } = useAppStore();

  useEffect(() => {
    // Initial fetch of projects and settings
    api.getProjects().then((data) => setProjects(data));
    api.getProviderSettings().then((data) => setProviderSettings(data));
  }, []);

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-slate-950 text-slate-100 font-sans">
      {/* Global Activity Bar */}
      <div className="w-14 bg-slate-950 border-r border-slate-800 flex flex-col items-center py-4 justify-between shrink-0 select-none">
        <div className="flex flex-col items-center gap-4">
          <div className="w-8 h-8 rounded-lg bg-indigo-600 flex items-center justify-center font-bold text-white shadow-indigo-500/20 shadow-md">
            AI
          </div>

          <div className="h-px w-6 bg-slate-800 my-1" />

          <button
            onClick={() => setCurrentView('dashboard')}
            className={`p-2.5 rounded-lg transition-colors ${
              currentView === 'dashboard'
                ? 'bg-indigo-600/20 text-indigo-400'
                : 'text-slate-500 hover:text-slate-300 hover:bg-slate-900'
            }`}
            title={t('nav.dashboard')}
          >
            <LayoutDashboard className="w-5 h-5" />
          </button>

          <button
            onClick={() => {
              if (activeProject) setCurrentView('workspace');
              else setCurrentView('dashboard');
            }}
            disabled={!activeProject}
            className={`p-2.5 rounded-lg transition-colors ${
              currentView === 'workspace'
                ? 'bg-indigo-600/20 text-indigo-400'
                : !activeProject
                ? 'opacity-30 cursor-not-allowed text-slate-600'
                : 'text-slate-500 hover:text-slate-300 hover:bg-slate-900'
            }`}
            title={activeProject ? t('nav.workspace') : t('nav.workspaceLocked')}
          >
            <Code className="w-5 h-5" />
          </button>
        </div>

        <div className="flex flex-col items-center gap-3">
          <LanguageSwitch />
          <button
            onClick={() => setCurrentView('settings')}
            className={`p-2.5 rounded-lg transition-colors ${
              currentView === 'settings'
                ? 'bg-indigo-600/20 text-indigo-400'
                : 'text-slate-500 hover:text-slate-300 hover:bg-slate-900'
            }`}
            title={t('nav.settings')}
          >
            <Settings className="w-5 h-5" />
          </button>
        </div>
      </div>

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col h-full overflow-hidden">
        <UpdateBanner onOpen={() => { setSettingsTab('updates'); setCurrentView('settings'); }} />
        {currentView === 'dashboard' && <DashboardView />}
        {currentView === 'workspace' && <WorkspaceLayout />}
        {currentView === 'settings' && <SettingsView />}
      </div>
      <WhatsNewModal />
    </div>
  );
};

export default App;
