import type { Message, ToolCall } from '../types';

/** One short human line for a tool call, e.g. "Reading backend/api/routes.py". Mirrors the backend wording. */
export const describeCall = (tc: ToolCall): string => {
  const a = tc.arguments || {};
  const clip = (v: unknown, n = 60) => {
    const t = String(v ?? '').replace(/\s+/g, ' ').trim();
    return t.length > n ? t.slice(0, n - 1) + '…' : t;
  };
  const path = clip(a.filepath || a.subpath || '.', 70);
  switch (tc.name) {
    case 'list_dir': return `Listing ${path}`;
    case 'read_file': return `Reading ${path}${a.start_line > 1 ? ` (from line ${a.start_line})` : ''}`;
    case 'write_file': return `Writing ${path}`;
    case 'edit_file': return `Editing ${path}`;
    case 'delete_file': return `Deleting ${path}`;
    case 'search_files': return `Searching for "${clip(a.pattern, 40)}"`;
    case 'find_files': return `Finding files matching "${clip(a.pattern, 40)}"`;
    case 'run_terminal': return `Running command:\n${String(a.command ?? '')}`;
    case 'git_status': return 'Checking git status';
    case 'git_diff': return 'Reading git diff';
    case 'git_commit': return 'Committing changes';
    case 'git_init': return 'Initialising git';
    default: return `Running ${tc.name}`;
  }
};

const plural = (n: number, one: string, many = one + 's') => `${n} ${n === 1 ? one : many}`;

/** "Explored 6 · Edited 1 file · Ran 2 commands" - the single line that stands in for a run of tool calls. */
export const summarizeActivity = (calls: ToolCall[]): string => {
  const explore = calls.filter((c) => ['list_dir', 'read_file', 'search_files', 'find_files'].includes(c.name)).length;
  const edited = new Set(calls.filter((c) => ['write_file', 'edit_file'].includes(c.name)).map((c) => String(c.arguments?.filepath)));
  const deleted = calls.filter((c) => c.name === 'delete_file').length;
  const ran = calls.filter((c) => c.name === 'run_terminal').length;
  const git = calls.filter((c) => c.name.startsWith('git_')).length;
  const parts: string[] = [];
  if (explore) parts.push(`Explored ${explore}`);
  if (edited.size) parts.push(`Edited ${plural(edited.size, 'file')}`);
  if (deleted) parts.push(`Deleted ${deleted}`);
  if (ran) parts.push(`Ran ${plural(ran, 'command')}`);
  if (git) parts.push(`Git ×${git}`);
  return parts.join(' · ') || `${plural(calls.length, 'action')}`;
};

export type ChatItem =
  | { kind: 'message'; key: string; msg: Message }
  | { kind: 'notice'; key: string; text: string }
  | { kind: 'activity'; key: string; calls: ToolCall[] };

/**
 * Turns the raw message list into chat items:
 *  - user / assistant text stay as bubbles (tool calls are stripped out of them),
 *  - tool-call rounds and tool outputs collapse into ONE compact activity row per run,
 *  - local notices (provider/key handoff) become a thin status line.
 */
export const buildChatItems = (messages: Message[]): ChatItem[] => {
  const items: ChatItem[] = [];
  const pushCalls = (calls: ToolCall[], key: string) => {
    if (!calls.length) return;
    const last = items[items.length - 1];
    if (last && last.kind === 'activity') last.calls.push(...calls);
    else items.push({ kind: 'activity', key: `act-${key}`, calls: [...calls] });
  };

  messages.filter(Boolean).forEach((msg, i) => {
    const key = msg.id || String(i);
    const text = typeof msg.content === 'string' ? msg.content.trim() : '';
    if (msg.role === 'notice') {
      items.push({ kind: 'notice', key, text });
    } else if (msg.role === 'tool' || msg.role === 'system') {
      return; // tool outputs are folded into the activity row; system prompts are never shown
    } else if (msg.role === 'assistant') {
      if (text) items.push({ kind: 'message', key, msg });
      pushCalls(Array.isArray(msg.tool_calls) ? msg.tool_calls : [], key);
    } else if (text) {
      items.push({ kind: 'message', key, msg });
    }
  });
  return items;
};
