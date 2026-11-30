import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {PipelineChat, type DataModelPreview} from './PipelineChat';
import './demo.css';

const key = 'peach-chat-session';

function Demo() {
  const [sessionId, setSessionId] = useState<string | undefined>(() => localStorage.getItem(key) ?? undefined);
  const [generation, setGeneration] = useState(0);
  const [preview, setPreview] = useState<DataModelPreview | null>(null);

  function newChat() {
    localStorage.removeItem(key);
    setSessionId(undefined);
    setPreview(null);
    setGeneration(value => value + 1);
  }

  return <div className="pc-demo-shell">
    <div className="pc-demo-toolbar">
      <button onClick={newChat} disabled={!sessionId}>新聊天</button>
      {preview && <label className="pc-demo-preview">
        <span>DataModel · {preview.validated ? '已校验' : '待校验'}</span>
        <textarea aria-label="DataModel XML" readOnly value={preview.xml}/>
      </label>}
    </div>
    <div className="pc-demo-chat">
      <PipelineChat key={generation} sessionId={sessionId} onDataModelChange={setPreview} onSessionCreated={id => {localStorage.setItem(key, id); setSessionId(id);}}/>
    </div>
  </div>;
}

createRoot(document.getElementById('root')!).render(<Demo/>);
