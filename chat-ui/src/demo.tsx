import {useMemo, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ChatClient, type Model, type ModelConfig} from './client';
import {ModelConfigModal} from './ModelConfigModal';
import {PipelineChat, type DataModelPreview} from './PipelineChat';
import './demo.css';

const key = 'peach-chat-session';

function Demo() {
  const client = useMemo(() => new ChatClient('/api'), []);
  const [sessionId, setSessionId] = useState<string | undefined>(() => localStorage.getItem(key) ?? undefined);
  const [generation, setGeneration] = useState(0);
  const [previews, setPreviews] = useState<DataModelPreview[]>([]);
  const [packetType, setPacketType] = useState('');
  const [showModelConfig, setShowModelConfig] = useState(false);
  const [models, setModels] = useState<Model[]>([]);
  const [modelRefreshKey, setModelRefreshKey] = useState(0);
  const [preferredModel, setPreferredModel] = useState<string | undefined>(undefined);
  const preview = previews.find(item => item.packet_type === packetType) ?? previews[0];

  function newChat() {
    localStorage.removeItem(key);
    setSessionId(undefined);
    setPreviews([]);
    setPacketType('');
    setGeneration(value => value + 1);
  }

  async function openModelConfig() {
    const controller = new AbortController();
    try {
      setModels(await client.models(controller.signal));
    } catch {
      setModels([]);
    }
    setShowModelConfig(true);
  }

  async function handleSaveModel(config: ModelConfig) {
    const saved = await client.saveModel(config);
    setPreferredModel(saved.name);
    setModelRefreshKey(value => value + 1);
    setShowModelConfig(false);
  }

  return <div className="pc-demo-shell">
    <div className="pc-demo-toolbar">
      <div className="pc-demo-actions">
        <button onClick={newChat} disabled={!sessionId}>新聊天</button>
        <button onClick={() => void openModelConfig()}>配置模型</button>
      </div>
      {preview && <section className="pc-demo-preview" aria-label="DataModel 预览">
        <label>消息类型 <select aria-label="DataModel 消息类型" value={preview.packet_type} onChange={event => setPacketType(event.target.value)}>
          {previews.map(item => <option key={item.packet_type} value={item.packet_type}>{item.packet_type}</option>)}
        </select></label>
        <span>DataModel · {preview.packet_type} · {preview.validated ? '已校验' : '待校验'}</span>
        <textarea aria-label="DataModel XML" readOnly value={preview.xml}/>
      </section>}
    </div>
    <div className="pc-demo-chat">
      <PipelineChat key={generation} sessionId={sessionId} modelRefreshKey={modelRefreshKey} preferredModel={preferredModel} onDataModelChange={setPreviews} onSessionCreated={id => {localStorage.setItem(key, id); setSessionId(id);}}/>
    </div>
    {showModelConfig && <ModelConfigModal models={models} initialModelName={preferredModel} onSave={handleSaveModel} onClose={() => setShowModelConfig(false)}/>}
  </div>;
}

createRoot(document.getElementById('root')!).render(<Demo/>);
