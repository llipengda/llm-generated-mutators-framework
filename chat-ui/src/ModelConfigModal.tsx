import { useState, type FormEvent } from 'react';
import type { EndpointConfig, Model, ModelConfig } from './client';

export interface ModelConfigModalProps {
  models: Model[];
  initialModelName?: string;
  onSave: (config: ModelConfig) => Promise<void>;
  onClose: () => void;
}

interface FormState {
  editingName: string | null;
  name: string;
  genUrl: string;
  genModel: string;
  genKey: string;
  embUrl: string;
  embModel: string;
  embKey: string;
}

function fromModel(model?: Model): FormState {
  if (!model) {
    return {editingName: null, name: '', genUrl: '', genModel: '', genKey: '', embUrl: '', embModel: '', embKey: ''};
  }
  return {
    editingName: model.name,
    name: model.name,
    genUrl: model.generate?.url ?? '',
    genModel: model.generate?.model ?? '',
    genKey: '',
    embUrl: model.embedding?.url ?? '',
    embModel: model.embedding?.model ?? '',
    embKey: '',
  };
}

function buildEndpoint(url: string, model: string, key: string, previousUrl?: string): EndpointConfig {
  const endpoint: EndpointConfig = {url: url.trim(), model: model.trim()};
  if (key || previousUrl !== endpoint.url) {
    endpoint.api_key = key;
  }
  return endpoint;
}

export function ModelConfigModal({models, initialModelName, onSave, onClose}: ModelConfigModalProps) {
  const initialModel = models.find(m => m.name === initialModelName);
  const [form, setForm] = useState<FormState>(() => fromModel(initialModel));
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const editingModel = form.editingName ? models.find(m => m.name === form.editingName) : undefined;

  function selectProfile(model?: Model) {
    setError('');
    setForm(fromModel(model));
  }

  function copyGenerateToEmbedding() {
    setForm(prev => ({...prev, embUrl: prev.genUrl, embKey: prev.genKey}));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    if (!form.name.trim() || !form.genUrl.trim() || !form.genModel.trim() || !form.embUrl.trim() || !form.embModel.trim()) {
      setError('请填写配置名称、生成模型和向量模型的 URL 与模型名称。');
      return;
    }
    setError('');
    setSaving(true);
    try {
      await onSave({
        name: form.name.trim(),
        generate: buildEndpoint(form.genUrl, form.genModel, form.genKey, editingModel?.generate?.url),
        embedding: buildEndpoint(form.embUrl, form.embModel, form.embKey, editingModel?.embedding?.url),
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="pc-modal-backdrop" onClick={e => {if (e.target === e.currentTarget && !saving) onClose();}}>
      <div className="pc-modal" role="dialog" aria-modal="true" aria-label="配置模型">
        <div className="pc-modal-header">
          <h3>配置模型</h3>
          <button type="button" onClick={onClose} disabled={saving} aria-label="关闭模型配置">×</button>
        </div>
        {models.length > 0 && (
          <div className="pc-modal-tabs" role="tablist" aria-label="已有模型配置">
            <button type="button" className={form.editingName === null ? 'pc-tab-active' : ''} onClick={() => selectProfile(undefined)}>+ 新建</button>
            {models.map(m => (
              <button key={m.name} type="button" className={form.editingName === m.name ? 'pc-tab-active' : ''} onClick={() => selectProfile(m)}>
                {m.name}
              </button>
            ))}
          </div>
        )}
        <form className="pc-modal-form" onSubmit={e => void submit(e)}>
          <label className="pc-field">
            <span>配置名称</span>
            <input type="text" value={form.name} onChange={e => setForm(p => ({...p, name: e.target.value}))} placeholder="例如 default" required />
          </label>
          <fieldset className="pc-fieldset">
            <legend>生成模型 (Generate)</legend>
            <label className="pc-field">
              <span>API Base URL</span>
              <input type="url" value={form.genUrl} onChange={e => setForm(p => ({...p, genUrl: e.target.value}))} placeholder="https://api.openai.com/v1" required />
            </label>
            <label className="pc-field">
              <span>模型名称</span>
              <input type="text" value={form.genModel} onChange={e => setForm(p => ({...p, genModel: e.target.value}))} placeholder="gpt-5.4" required />
            </label>
            <label className="pc-field">
              <span>API Key</span>
              <input type="password" value={form.genKey} onChange={e => setForm(p => ({...p, genKey: e.target.value}))} placeholder={editingModel ? '留空则保留原 API Key' : 'sk-...'} autoComplete="off" />
            </label>
          </fieldset>
          <fieldset className="pc-fieldset">
            <legend>
              <span>向量模型 (Embedding)</span>
              <button type="button" className="pc-inline-link" onClick={copyGenerateToEmbedding}>复用生成 URL 和 Key</button>
            </legend>
            <label className="pc-field">
              <span>API Base URL</span>
              <input type="url" value={form.embUrl} onChange={e => setForm(p => ({...p, embUrl: e.target.value}))} placeholder="https://api.openai.com/v1" required />
            </label>
            <label className="pc-field">
              <span>模型名称</span>
              <input type="text" value={form.embModel} onChange={e => setForm(p => ({...p, embModel: e.target.value}))} placeholder="text-embedding-3-small" required />
            </label>
            <label className="pc-field">
              <span>API Key</span>
              <input type="password" value={form.embKey} onChange={e => setForm(p => ({...p, embKey: e.target.value}))} placeholder={editingModel ? '留空则保留原 API Key' : 'sk-...'} autoComplete="off" />
            </label>
          </fieldset>
          {error && <p className="pc-error" role="alert">{error}</p>}
          <div className="pc-modal-actions">
            <button type="button" onClick={onClose} disabled={saving}>取消</button>
            <button type="submit" className="pc-primary" disabled={saving}>{saving ? '保存中…' : '保存'}</button>
          </div>
        </form>
      </div>
    </div>
  );
}
