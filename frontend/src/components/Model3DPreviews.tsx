import React from 'react';
import { Box, AlertTriangle, CheckCircle2, X } from 'lucide-react';
import { useAppStore } from '../stores/useAppStore';
import { api } from '../services/api';
import type { Model3DResult } from '../types';

const THREE_D_TOOLS = new Set([
  'create_solidcraft_project', 'modify_solidcraft_project', 'create_blender_project', 'modify_blender_project', 'inspect_3d_project',
]);

/** Turns a `tool_completed` event of a 3D tool into a preview card; null when the tool produced no rendered snapshot. */
export function toModel3dResult(toolCallId: string, toolName: string, result: any): Model3DResult | null {
  if (!THREE_D_TOOLS.has(toolName) || !result?.preview?.path) return null;
  const measure = result.measure || {};
  const size = measure.bbox_mm?.size ?? result.bbox_mm?.size ?? null;
  const params = Array.isArray(result.parameter_table) ? result.parameter_table.map((p: any) => String(p?.name ?? '')).filter(Boolean) : [];
  return {
    id: toolCallId,
    tool: toolName,
    engine: result.engine === 'blender' ? 'blender' : 'solidcraft',
    path: String(result.path || ''),
    previewPath: String(result.preview.path),
    status: result.status === 'needs_attention' ? 'needs_attention' : 'ok',
    issues: Array.isArray(result.issues) ? result.issues.map(String) : [],
    bodies: measure.body_count ?? result.object_count ?? null,
    volumeMm3: measure.volume_mm3 ?? null,
    bboxMm: Array.isArray(size) ? size : null,
    triangles: result.triangles ?? null,
    parameters: params,
    exports: Array.isArray(result.exports) ? result.exports.filter((e: any) => e?.ok).map((e: any) => String(e.format)) : [],
    at: Date.now(),
  };
}

const fmt = (n: number) => (Math.abs(n) >= 100 ? Math.round(n).toString() : Number(n.toFixed(2)).toString());

/** The newest 3D build results of this chat: rendered thumbnail + a one-line summary badge. Click a thumbnail to open it full size. */
export const Model3DPreviews: React.FC = () => {
  const models = useAppStore((s) => s.models3d);
  const clear = useAppStore((s) => s.clearModels3d);
  const projectId = useAppStore((s) => s.activeProject?.id);
  if (!projectId || models.length === 0) return null;

  return (
    <div className="space-y-2" data-testid="model3d-previews">
      <div className="flex items-center justify-between px-1 text-[10px] uppercase font-semibold tracking-wide text-slate-500">
        <span className="inline-flex items-center gap-1"><Box className="h-3 w-3" /> 3D previews</span>
        <button onClick={clear} className="inline-flex items-center gap-0.5 text-slate-500 hover:text-slate-300" title="Hide these previews"><X className="h-3 w-3" /> clear</button>
      </div>
      {[...models].reverse().slice(0, 4).map((m) => {
        const url = api.preview3dUrl(projectId, m.previewPath);
        const unit = m.engine === 'solidcraft' ? 'bodies' : 'objects';
        return (
          <div key={m.id} className={`flex gap-2.5 rounded-lg border p-2 ${m.status === 'ok' ? 'border-slate-800 bg-slate-900/60' : 'border-amber-700/60 bg-amber-950/20'}`}>
            <a href={url} target="_blank" rel="noreferrer" title="Open the full-size preview" className="shrink-0">
              <img src={url} alt={`Preview of ${m.path}`} className="h-20 w-28 rounded border border-slate-700 bg-slate-950 object-contain" loading="lazy" />
            </a>
            <div className="min-w-0 flex-1 space-y-1 text-[11px] leading-snug">
              <div className="flex items-center gap-1.5">
                {m.status === 'ok' ? <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" /> : <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-400" />}
                <span className="truncate font-mono text-slate-200" title={m.path}>{m.path}</span>
                <span className="shrink-0 rounded bg-slate-800 px-1.5 py-px text-[9px] uppercase text-slate-400">{m.engine}</span>
              </div>
              <div className="flex flex-wrap gap-x-2 gap-y-0.5 text-slate-400">
                {m.bodies != null && <span>{m.bodies} {unit}</span>}
                {m.bboxMm && <span>{m.bboxMm.map(fmt).join(' × ')} mm</span>}
                {m.volumeMm3 != null && <span>{fmt(m.volumeMm3)} mm³</span>}
                {m.triangles != null && <span>{m.triangles} tris</span>}
                {m.parameters.length > 0 && <span title={m.parameters.join(', ')}>{m.parameters.length} parameters</span>}
                {m.exports.length > 0 && <span>→ {m.exports.join(', ')}</span>}
              </div>
              {m.issues.length > 0 && <div className="text-amber-300">{m.issues[0]}{m.issues.length > 1 ? ` (+${m.issues.length - 1} more)` : ''}</div>}
            </div>
          </div>
        );
      })}
    </div>
  );
};
