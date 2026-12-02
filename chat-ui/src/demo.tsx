import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {PipelineChat, type DataModelPreview} from './PipelineChat';
import './demo.css';

const key = 'peach-chat-session';

function Demo() {
  const [sessionId, setSessionId] = useState<string | undefined>(() => localStorage.getItem(key) ?? undefined);
  const [generation, setGeneration] = useState(0);
  const [previews, setPreviews] = useState<DataModelPreview[]>([]);
  const [packetType, setPacketType] = useState('');
  const preview = previews.find(item => item.packet_type === packetType) ?? previews[0];

  function newChat() {
    localStorage.removeItem(key);
    setSessionId(undefined);
    setPreviews([]);
    setPacketType('');
    setGeneration(value => value + 1);
  }

  return <div className="pc-demo-shell">
    <div className="pc-demo-toolbar">
      <button onClick={newChat} disabled={!sessionId}>新聊天</button>
      {preview && <section className="pc-demo-preview" aria-label="DataModel 预览">
        <label>消息类型 <select aria-label="DataModel 消息类型" value={preview.packet_type} onChange={event => setPacketType(event.target.value)}>
          {previews.map(item => <option key={item.packet_type} value={item.packet_type}>{item.packet_type}</option>)}
        </select></label>
        <span>DataModel · {preview.packet_type} · {preview.validated ? '已校验' : '待校验'}</span>
        <textarea aria-label="DataModel XML" readOnly value={preview.xml}/>
      </section>}
    </div>
    <div className="pc-demo-chat">
      <PipelineChat key={generation} sessionId={sessionId} onDataModelChange={setPreviews} onSessionCreated={id => {localStorage.setItem(key, id); setSessionId(id);}}/>
    </div>
  </div>;
}

createRoot(document.getElementById('root')!).render(<Demo/>);
