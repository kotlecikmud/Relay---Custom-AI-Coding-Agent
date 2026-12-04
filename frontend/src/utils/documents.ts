import type { DocumentAttachment } from '../types';

export const MAX_DOCUMENTS = 8;
const MAX_BYTES = 25 * 1024 * 1024;     // the backend refuses anything bigger
const EXT: Record<string, DocumentAttachment['kind']> = { txt: 'txt', md: 'md', markdown: 'md', pdf: 'pdf' };

const extOf = (name: string) => (name.split('.').pop() || '').toLowerCase();

/** True for the files that count as documents (TXT / MD / PDF) - by extension, because browsers report no type for .md. */
export const isDocumentFile = (f: File) => extOf(f.name) in EXT || f.type === 'application/pdf';

export const DOCUMENT_ACCEPT = '.txt,.md,.markdown,.pdf,text/plain,text/markdown,application/pdf';

const readBase64 = (blob: Blob): Promise<string> =>
  new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).replace(/^data:[^;]*;base64,/, ''));
    r.onerror = () => reject(new Error('Could not read the file.'));
    r.readAsDataURL(blob);
  });

/** A dropped / picked file as an attachment (the server extracts the text, also from PDFs). */
export async function fileToDocument(file: File): Promise<DocumentAttachment> {
  const kind = EXT[extOf(file.name)] ?? (file.type === 'application/pdf' ? 'pdf' : undefined);
  if (!kind) throw new Error(`${file.name || 'File'} is not a TXT, MD or PDF document.`);
  if (file.size === 0) throw new Error(`${file.name} is empty.`);
  if (file.size > MAX_BYTES) throw new Error(`${file.name} is larger than 25 MB.`);
  return { name: file.name, kind, mime: file.type || undefined, data: await readBase64(file), chars: undefined };
}

export const formatDocSize = (d: DocumentAttachment) =>
  d.chars ? `${d.chars >= 10000 ? Math.round(d.chars / 1000) + 'k' : d.chars} chars${d.pages ? `, ${d.pages} p.` : ''}` : '';
