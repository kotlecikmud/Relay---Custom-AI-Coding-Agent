import type { ImageAttachment } from '../types';

export const MAX_IMAGES = 4;
const ACCEPTED = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
const MAX_EDGE = 1600;            // longest side after downscaling
const DOWNSCALE_ABOVE = 1.5 * 1024 * 1024;
const HARD_LIMIT = 5 * 1024 * 1024; // the backend rejects anything bigger

const readAsDataUrl = (blob: Blob): Promise<string> =>
  new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(new Error('Could not read the image.'));
    r.readAsDataURL(blob);
  });

const loadImage = (src: string): Promise<HTMLImageElement> =>
  new Promise((resolve, reject) => {
    const img = new window.Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('Could not decode the image.'));
    img.src = src;
  });

const splitDataUrl = (url: string) => {
  const m = /^data:([^;]+);base64,(.*)$/s.exec(url);
  if (!m) throw new Error('Unexpected image data.');
  return { mime: m[1], data: m[2] };
};

/** Turns a picked / pasted / dropped file into an attachment, shrinking big screenshots first. */
export async function fileToAttachment(file: File): Promise<ImageAttachment> {
  if (!ACCEPTED.includes(file.type)) throw new Error(`${file.name || 'File'} is not a PNG, JPEG, WebP or GIF image.`);
  let url = await readAsDataUrl(file);
  const animated = file.type === 'image/gif';
  if (!animated) {
    const img = await loadImage(url);
    const longest = Math.max(img.naturalWidth, img.naturalHeight);
    if (file.size > DOWNSCALE_ABOVE || longest > MAX_EDGE * 1.5) {
      const scale = Math.min(1, MAX_EDGE / longest);
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      const ctx = canvas.getContext('2d');
      if (ctx) {
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        url = canvas.toDataURL('image/jpeg', 0.85);
      }
    }
  }
  const { mime, data } = splitDataUrl(url);
  if ((data.length * 3) / 4 > HARD_LIMIT) throw new Error(`${file.name || 'Image'} is larger than 5 MB.`);
  return { mime, data, name: file.name || undefined };
}

export const toDataUrl = (img: ImageAttachment) => `data:${img.mime};base64,${img.data}`;
