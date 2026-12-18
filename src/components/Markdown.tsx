import Markdown,{defaultUrlTransform} from 'react-markdown';
import {isTauri,invoke} from '@tauri-apps/api/core';
import {onThisComputer} from '../lib/environment';
import remarkGfm from 'remark-gfm';
import rehypeHighlight from 'rehype-highlight';
import type {ComponentProps} from 'react';
import type {ExtraProps} from 'react-markdown';
import {Copy} from 'lucide-react';
import {useWorkspace} from '../app/context';
// A relative path with an extension, optionally :line, as agents write them: `src/app.py:42`.
const FILE_REF=/^(?:[\w@.+-]+\/)*[\w@+-][\w@.+-]*\.[A-Za-z0-9]{1,8}(?::(\d+))?$/;
function parseFileRef(text:string){const m=text.match(FILE_REF);if(!m||text.startsWith('http')||!text.includes('.'))return null;const line=m[1]?Number(m[1]):undefined;return {path:line?text.slice(0,text.lastIndexOf(':')):text,line}}
// A code block carries its own copy button, so a snippet can be taken without selecting it by hand.
function Pre({node:_node,...props}:ComponentProps<'pre'>&ExtraProps){const {copy}=useWorkspace();
 return <div className="code-wrap"><pre {...props}/><button type="button" className="code-copy" title="Copy code" aria-label="Copy code" onClick={e=>copy((e.currentTarget.previousElementSibling?.textContent||'').replace(/\n$/,''))}><Copy size={13}/></button></div>}
// Agents link files they made as file:///C:/x, C:\x (which Markdown percent-encodes), \\server\x or /home/x. These keep
// their href, which react-markdown would otherwise blank as an unknown scheme; javascript: and the rest still are.
const LOCAL=/^(file:|[a-z]:(\/|%5c)|%5c%5c|\/)/i;
const urlTransform=(url:string)=>LOCAL.test(url)&&!url.startsWith('//')?url:defaultUrlTransform(url);
export function localPath(href:string){
 if(!LOCAL.test(href)||href.startsWith('//'))return null;
 let p=href;
 if(/^file:/i.test(p)){p=p.replace(/^file:(\/\/)?/i,'');if(/^\/[a-z]:/i.test(p))p=p.slice(1);else if(!p.startsWith('/'))p='//'+p}
 try{p=decodeURIComponent(p)}catch{/* a literal % in the name */}
 if(/^[a-z]:/i.test(p)||p.startsWith('//')||p.startsWith('\\'))p=p.replace(/\//g,'\\');
 return p.replace(/#.*$/,'').replace(/:\d+$/,'');
}
export function MarkdownOutput({text,onFile}:{text:string;onFile?:(path:string,line?:number)=>void}){
 const {notify}=useWorkspace();
 // A web link belongs in the browser, not in place of the app; a file or folder opens on this computer.
 const a=({node:_node,...props}:ComponentProps<'a'>&ExtraProps)=>{const href=props.href||'',local=localPath(href),ref=!local&&onFile&&!/^[a-z][a-z0-9+.-]*:|^#/i.test(href)?parseFileRef(decodeURIComponent(href)):null;
  if(/^(https?:|mailto:)/i.test(href))return <a {...props} target="_blank" rel="noreferrer"/>;
  if(ref)return <a {...props} title={`Open ${ref.path}`} onClick={e=>{e.preventDefault();onFile!(ref.path,ref.line)}}/>;
  if(!local)return <a {...props}/>;
  return <a {...props} title={`Open ${local}`} onClick={async e=>{e.preventDefault();
   if(!isTauri()||!onThisComputer){notify('That file is on the computer running Frontier; open it there.');return}
   try{await invoke('open_path',{path:local})}catch(err){notify(String((err as Error)?.message||err))}}}/>};
 const code=(props:ComponentProps<'code'>)=>{const {children,className,...rest}=props;const raw=typeof children==='string'?children:Array.isArray(children)&&typeof children[0]==='string'&&children.length===1?children[0]:null;const ref=onFile&&!className&&raw&&!raw.includes('\n')?parseFileRef(raw.trim()):null;
  return ref?<button type="button" className="file-link" title={`Open ${ref.path}${ref.line?` at line ${ref.line}`:''}`} onClick={()=>onFile!(ref.path,ref.line)}>{raw}</button>:<code className={className} {...rest}>{children}</code>};
 return <div className="markdown"><Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]} urlTransform={urlTransform} components={{code,pre:Pre,a}}>{text}</Markdown></div>;
}
