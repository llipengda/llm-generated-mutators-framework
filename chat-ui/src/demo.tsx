import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {PipelineChat} from './PipelineChat';
import './demo.css';

const key = 'peach-chat-session';

function Demo() {
  const [sessionId, setSessionId] = useState<string | undefined>(() => localStorage.getItem(key) ?? undefined);
  const [generation, setGeneration] = useState(0);

  function newChat() {
    localStorage.removeItem(key);
    setSessionId(undefined);
    setGeneration(value => value + 1);
  }

  return <div className="pc-demo-shell">
    <div className="pc-demo-toolbar"><button onClick={newChat} disabled={!sessionId}>新聊天</button></div>
    <div className="pc-demo-chat">
      <PipelineChat key={generation} sessionId={sessionId} onSessionCreated={id => {localStorage.setItem(key, id); setSessionId(id);}}/>
    </div>
  </div>;
}

createRoot(document.getElementById('root')!).render(<Demo/>);
