import { create } from 'zustand';
import { api } from '../services/api';
import type { UpdateStatus } from '../types/updates';

const DISMISS_KEY = 'relay.update.dismissed';

function readDismissed(): string | null {
  try {
    return sessionStorage.getItem(DISMISS_KEY);
  } catch {
    return null;
  }
}

interface UpdateState {
  status: UpdateStatus | null;
  /** key (sha or result timestamp) of the notification the user closed during this browser session */
  dismissed: string | null;
  refresh: () => Promise<void>;
  dismiss: (key: string) => void;
  setStatus: (s: UpdateStatus) => void;
  /** lets the banner open Settings directly on the Updates tab */
  settingsTab: string | null;
  setSettingsTab: (tab: string | null) => void;
}

export const useUpdateStore = create<UpdateState>((set) => ({
  status: null,
  dismissed: readDismissed(),
  settingsTab: null,
  setSettingsTab: (settingsTab) => set({ settingsTab }),
  setStatus: (status) => set({ status }),
  refresh: async () => {
    try {
      set({ status: await api.getUpdateStatus() });
    } catch {
      /* server restarting or offline: keep what we have */
    }
  },
  dismiss: (key) => {
    try {
      sessionStorage.setItem(DISMISS_KEY, key);
    } catch {
      /* ignore */
    }
    set({ dismissed: key });
  },
}));
