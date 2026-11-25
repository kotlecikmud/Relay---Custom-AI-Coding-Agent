import { api } from '../services/api';
import { useAppStore } from '../stores/useAppStore';

let inFlight: Promise<void> | null = null;

/**
 * Re-read the file tree and the git status from disk and put them in the store. Updates are skipped when nothing changed, so
 * polling does not re-render the sidebar. Resolves when done; rejects (so a button can show it) when the server cannot be reached.
 * Calls made while one is running share that run.
 */
export function syncWorkspace(projectId: string): Promise<void> {
  if (inFlight) return inFlight;
  inFlight = (async () => {
    const [files, status] = await Promise.all([api.getFiles(projectId), api.getGitStatus(projectId)]);
    const s = useAppStore.getState();
    if (s.activeProject?.id !== projectId) return;           // the user switched project while this was loading
    const tree = files?.tree || [];
    if (JSON.stringify(tree) !== JSON.stringify(s.fileTree)) s.setFileTree(tree);
    if (JSON.stringify(status) !== JSON.stringify(s.gitStatus)) s.setGitStatus(status);
  })().finally(() => {
    inFlight = null;
  });
  return inFlight;
}
