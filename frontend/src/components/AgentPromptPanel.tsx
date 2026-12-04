import React, { useEffect, useState } from 'react';
import { Bot, RotateCcw, Save } from 'lucide-react';
import { api } from '../services/api';

type SectionKey = 'system_prompt' | 'rules' | 'guidance';

const SECTIONS: { key: SectionKey; title: string; help: string; rows: number }[] = [
  {
    key: 'system_prompt',
    title: 'System prompt',
    help: 'Opening instruction that defines who the agent is. Project name, path, OS and detected languages are added automatically below it.',
    rows: 3,
  },
  {
    key: 'rules',
    title: 'Rules & Policies',
    help: 'The numbered rules the agent follows (inspect before editing, safety, planning, ...). Add, remove or rewrite any of them.',
    rows: 8,
  },
  {
    key: 'guidance',
    title: 'Working-in-a-large-repository guidance',
    help: 'How the agent searches, reads and finishes tasks. The repository map and project memory are always appended automatically.',
    rows: 12,
  },
];

interface Props {
  onStatus: (msg: { type: 'success' | 'error'; text: string }) => void;
}

export const AgentPromptPanel: React.FC<Props> = ({ onStatus }) => {
  const [values, setValues] = useState<Record<SectionKey, string> | null>(null);
  const [saved, setSaved] = useState<Record<SectionKey, string> | null>(null);
  const [defaults, setDefaults] = useState<Record<SectionKey, string> | null>(null);
  const [saving, setSaving] = useState(false);

  const apply = (data: any) => {
    setValues({ ...data.sections });
    setSaved({ ...data.sections });
    setDefaults({ ...data.defaults });
  };

  useEffect(() => {
    api
      .getAgentPrompt()
      .then(apply)
      .catch((err: any) => onStatus({ type: 'error', text: err.message || 'Failed to load agent prompt' }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!values || !saved || !defaults) {
    return <div className="text-sm text-slate-400">Loading...</div>;
  }

  const dirty = SECTIONS.some((s) => values[s.key] !== saved[s.key]);

  const handleSave = async () => {
    setSaving(true);
    try {
      apply(await api.updateAgentPrompt(values));
      onStatus({ type: 'success', text: 'Agent prompt saved. It applies to the next task you start.' });
    } catch (err: any) {
      onStatus({ type: 'error', text: err.message || 'Failed to save agent prompt' });
    } finally {
      setSaving(false);
    }
  };

  const handleResetAll = async () => {
    if (!window.confirm('Reset the system prompt, rules and guidance to the built-in defaults?')) return;
    setSaving(true);
    try {
      apply(await api.resetAgentPrompt());
      onStatus({ type: 'success', text: 'Agent prompt reset to defaults.' });
    } catch (err: any) {
      onStatus({ type: 'error', text: err.message || 'Failed to reset agent prompt' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="bg-slate-950 border border-slate-800 rounded-2xl p-6 space-y-6">
      <div>
        <h2 className="text-lg font-semibold flex items-center gap-2">
          <Bot className="w-5 h-5 text-indigo-400" /> Agent System Prompt & Rules
        </h2>
        <p className="text-xs text-slate-400 mt-1">
          Edit the instructions sent to the agent at the start of every task. Changes are global and take effect
          on the next task (a task that is already running keeps the prompt it started with).
        </p>
      </div>

      {SECTIONS.map((s) => (
        <div key={s.key} className="space-y-1.5">
          <div className="flex items-center justify-between">
            <label className="block text-sm font-medium text-slate-200">
              {s.title}
              {values[s.key] !== defaults[s.key] && (
                <span className="ml-2 text-[10px] uppercase tracking-wide text-amber-400">customized</span>
              )}
            </label>
            <button
              type="button"
              disabled={values[s.key] === defaults[s.key]}
              onClick={() => setValues({ ...values, [s.key]: defaults[s.key] })}
              className="text-xs text-slate-400 hover:text-white disabled:opacity-30 flex items-center gap-1"
            >
              <RotateCcw className="w-3 h-3" /> Default
            </button>
          </div>
          <p className="text-xs text-slate-500">{s.help}</p>
          <textarea
            value={values[s.key]}
            rows={s.rows}
            spellCheck={false}
            onChange={(e) => setValues({ ...values, [s.key]: e.target.value })}
            className="w-full bg-slate-900 border border-slate-800 rounded-xl px-3.5 py-2.5 text-xs font-mono text-slate-100 focus:outline-none focus:border-indigo-500 resize-y"
          />
        </div>
      ))}

      <div className="flex items-center gap-3">
        <button
          type="button"
          disabled={!dirty || saving}
          onClick={handleSave}
          className="bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white font-medium px-4 py-2 rounded-xl text-sm flex items-center gap-2 transition-all shadow-md shadow-indigo-600/20"
        >
          <Save className="w-4 h-4" /> Save
        </button>
        <button
          type="button"
          disabled={saving}
          onClick={handleResetAll}
          className="text-sm text-slate-400 hover:text-white px-3 py-2 flex items-center gap-2"
        >
          <RotateCcw className="w-4 h-4" /> Reset all to defaults
        </button>
      </div>
    </div>
  );
};
