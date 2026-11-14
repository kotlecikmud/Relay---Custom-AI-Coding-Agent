/** Line-level diff helpers used by the diff tabs (badge "+3 -1") and for choosing a baseline. */

export interface DiffStats {
  added: number;
  removed: number;
}

/** CRLF / CR -> LF, so a Windows checkout does not make every line look changed. */
export const normalizeEol = (text: string): string => text.replace(/\r\n?/g, '\n');

/**
 * Number of added / removed lines between two texts (Myers O(ND) diff).
 * Returns null when the files differ too much to count cheaply - callers just hide the badge then.
 */
export function lineDiffStats(a: string, b: string): DiffStats | null {
  const A = normalizeEol(a).split('\n');
  const B = normalizeEol(b).split('\n');

  let start = 0;
  while (start < A.length && start < B.length && A[start] === B[start]) start++;
  let endA = A.length;
  let endB = B.length;
  while (endA > start && endB > start && A[endA - 1] === B[endB - 1]) {
    endA--;
    endB--;
  }
  const n = endA - start;
  const m = endB - start;
  if (n === 0) return { added: m, removed: 0 };
  if (m === 0) return { added: 0, removed: n };

  const max = Math.min(n + m, 4000);
  const offset = max;
  const v = new Int32Array(2 * max + 2);
  for (let d = 0; d <= max; d++) {
    for (let k = -d; k <= d; k += 2) {
      let x: number;
      if (k === -d || (k !== d && v[offset + k - 1] < v[offset + k + 1])) {
        x = v[offset + k + 1];
      } else {
        x = v[offset + k - 1] + 1;
      }
      let y = x - k;
      while (x < n && y < m && A[start + x] === B[start + y]) {
        x++;
        y++;
      }
      v[offset + k] = x;
      if (x >= n && y >= m) {
        const common = (n + m - d) / 2; // d = added + removed = n + m - 2 * LCS
        return { removed: n - common, added: m - common };
      }
    }
  }
  return null;
}

/** Cheap string fingerprint (FNV-1a). Used to give each version of a file its own Monaco model. */
export function hashText(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(36) + '-' + text.length.toString(36);
}

const LANGUAGES: Record<string, string> = {
  py: 'python', ts: 'typescript', tsx: 'typescript', js: 'javascript', jsx: 'javascript', mjs: 'javascript', cjs: 'javascript',
  json: 'json', md: 'markdown', html: 'html', htm: 'html', css: 'css', scss: 'scss', less: 'less',
  yml: 'yaml', yaml: 'yaml', toml: 'ini', ini: 'ini', xml: 'xml', svg: 'xml', sql: 'sql', sh: 'shell', bash: 'shell',
  bat: 'bat', cmd: 'bat', ps1: 'powershell', java: 'java', kt: 'kotlin', go: 'go', rs: 'rust', c: 'c', h: 'c',
  cpp: 'cpp', cc: 'cpp', hpp: 'cpp', cs: 'csharp', rb: 'ruby', php: 'php', swift: 'swift', lua: 'lua', vue: 'html',
};

export function languageFor(path: string): string {
  const name = path.split('/').pop() || path;
  if (name.toLowerCase() === 'dockerfile') return 'dockerfile';
  const ext = name.includes('.') ? name.split('.').pop()!.toLowerCase() : '';
  return LANGUAGES[ext] || 'plaintext';
}
