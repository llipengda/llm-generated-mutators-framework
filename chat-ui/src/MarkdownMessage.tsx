import {memo} from 'react';
import Markdown, {type Components} from 'react-markdown';
import remarkGfm from 'remark-gfm';

const plugins = [remarkGfm];
const components: Components = {
  a: ({href, title, children}) => href
    ? <a href={href} title={title} target="_blank" rel="noopener noreferrer">{children}</a>
    : <span>{children}</span>,
  table: ({children}) => <div className="pc-markdown-table"><table>{children}</table></div>,
};

export const MarkdownMessage = memo(function MarkdownMessage({text}: {text: string}) {
  return <div className="pc-markdown"><Markdown remarkPlugins={plugins} components={components} skipHtml>{text}</Markdown></div>;
});
