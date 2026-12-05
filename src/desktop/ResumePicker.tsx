import {useState} from 'react';
import {useQuery,useQueryClient} from '@tanstack/react-query';
import {LoaderCircle,Upload} from 'lucide-react';
import {useWorkspace} from '../app/context';
import {Modal} from '../components/ui';
import {api,date} from '../lib/api';
import type {Session} from '../types';

type CliConversation={source:'claude'|'codex'|'opencode'|'claude_chat';key:string;name:string;first:string;created_at:string;updated_at:string;messages:number;session_id:string|null};

const LABEL={claude:'Claude',codex:'Codex',opencode:'OpenCode',claude_chat:'Claude Chat'};

/** Recent Claude Code, Codex and OpenCode conversations about this folder, plus any imported Claude Chat export; the one picked becomes the current session. */
export function ResumePicker({open,projectId,onClose,onResumed}:{open:boolean;projectId:string;onClose:()=>void;onResumed:(s:Session)=>void}){
 const {path}=useWorkspace();
 const list=useQuery({queryKey:['cli-sessions',projectId],enabled:open,staleTime:0,queryFn:({signal})=>api.get<CliConversation[]>(path(`/projects/${projectId}/cli-sessions`),signal)});
 const client=useQueryClient();
 const [busy,setBusy]=useState(''),[error,setError]=useState('');
 async function upload(file?:File){
  if(!file)return;setBusy('export');setError('');
  try{const data=new FormData();data.append('file',file);await api.upload(path('/claude-chat-export'),data);await client.invalidateQueries({queryKey:['cli-sessions']})}
  catch(e){setError((e as Error).message)}finally{setBusy('')}
 }
 async function pick(c:CliConversation){
  setBusy(c.key);setError('');
  try{onResumed(await api.post<Session>(path(`/projects/${projectId}/cli-sessions/resume`),{source:c.source,key:c.key}))}
  catch(e){setError((e as Error).message)}finally{setBusy('')}
 }
 return <Modal open={open} onClose={onClose} title="Resume from CLI" description="Conversations you had with Claude Code, Codex or OpenCode in this project's folder, or in Claude Chat. The next turn by the same CLI tool continues its own session; a Claude Chat conversation, or another agent, picks it up from the transcript." wide>
  <p className="muted"><label className="button"><Upload size={13}/> {busy==='export'?'Reading export…':'Add a Claude Chat export'}<input type="file" accept=".zip,.json" hidden disabled={!!busy} onChange={e=>{upload(e.target.files?.[0]);e.target.value=''}}/></label> On claude.ai: Settings → Privacy → Export data. From the email, download the conversations zip (conversations-000.zip, plus any further parts) and add each one here.</p>
  {list.isPending?<p className="muted"><LoaderCircle size={14} className="spin"/> Reading Claude and Codex history…</p>:list.error?<p className="error-text">{list.error.message}</p>:
   !list.data?.length?<p className="muted">No Claude Code, Codex or OpenCode conversations were found for this folder, and no Claude Chat export has been added.</p>:
   <div className="resume-list" role="listbox" aria-label="Command line conversations">{list.data.map(c=><button key={`${c.source}:${c.key}`} role="option" aria-selected={false} disabled={!!busy} onClick={()=>pick(c)}>
    <span className={`resume-source ${c.source}`}>{LABEL[c.source]}</span>
    <span className="resume-text"><strong>{c.name}</strong>{c.first!==c.name&&<small>{c.first}</small>}</span>
    <span className="resume-meta">{busy===c.key?<LoaderCircle size={13} className="spin"/>:<>{date(c.updated_at)}<small>{c.messages} messages{c.session_id?' · imported':''}</small></>}</span>
   </button>)}</div>}
  {error&&<p className="error-text">{error}</p>}
 </Modal>;
}
