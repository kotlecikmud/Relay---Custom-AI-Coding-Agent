import { api } from '../services/api';
import { useAppStore } from '../stores/useAppStore';

/**
 * Re-read the file tree and the git status from disk and put them in the store.
 *
 * Non-blocking by design:
 *  - the tree and git status are loaded independently, so a slow `git status` never delays the tree (and vice versa);
 *  - background polling shares one run per kind, but a manual refresh (`force`) always starts its own request and its answer wins,
 *    so the Refresh button can never get stuck behind a hung poll;
 *  - every request has a time limit; a failure keeps showing the last good data and is reported through the returned result;
 *  - the store is only touched when something changed, so polling does not re-render the sidebar.
 */
export interface SyncResult {
  ok: boolean;
  treeError?: string;
  gitError?: string;
}

type Kind = 'tree' | 'git';
const inFlight: Record<Kind, Promise<string | undefined> | null> = { tree: null, git: null };
const generation: Record<Kind, number> = { tree: 0, git: 0 };

function run(kind: Kind, projectId: string, force: boolean): Promise<string | undefined> {
  if (!force && inFlight[kind]) return inFlight[kind]!;
  const myGen = ++generation[kind];
  const promise = (async (): Promise<string | undefined> => {
    try {
      if (kind === 'tree') {
        const res = await api.getFiles(projectId, '.', force);
        const s = useAppStore.getState();
        if (s.activeProject?.id !== projectId || myGen < generation[kind]) return undefined; // switched project / a newer request exists
        const tree = res?.tree || [];
        if (JSON.stringify(tree) !== JSON.stringify(s.fileTree)) s.setFileTree(tree);
      } else {
        const status = await api.getGitStatus(projectId, force);
        const s = useAppStore.getState();
        if (s.activeProject?.id !== projectId || myGen < generation[kind]) return undefined;
        if (JSON.stringify(status) !== JSON.stringify(s.gitStatus)) s.setGitStatus(status);
      }
      return undefined;
    } catch (err) {
      return err instanceof Error ? err.message : 'Could not refresh.';
    }
  })();
  inFlight[kind] = promise;
  promise.finally(() => {
    if (inFlight[kind] === promise) inFlight[kind] = null;
  });
  return promise;
}

export async function syncWorkspace(projectId: string, opts: { force?: boolean } = {}): Promise<SyncResult> {
  const force = !!opts.force;
  const [treeError, gitError] = await Promise.all([run('tree', projectId, force), run('git', projectId, force)]);
  return { ok: !treeError && !gitError, treeError, gitError };
}
