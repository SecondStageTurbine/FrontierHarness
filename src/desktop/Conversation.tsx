import {useEffect,useState} from 'react';
import {Check,ChevronRight,LoaderCircle,FileCode2,AlertTriangle,Square,ArrowRightLeft,Eye,Pencil,Zap,Clock,X,Undo2,FoldVertical,ShieldQuestion,MessageCircleQuestion,Users,FileText,Terminal,GitCompareArrows,ExternalLink,MessageSquare,Copy} from 'lucide-react';
import {MarkdownOutput} from '../components/Markdown';
import {duration,money} from '../lib/api';
import {working} from '../types';
import {useWorkspace} from '../app/context';
import {modeLabels,type Approval,type Message,type Mode,type Session,type Team as TeamState,type TeamVerified} from '../types';
export type InspectorTab='Activity'|'Files'|'Changes'|'Terminal'|'Preview'|'Tasks'|'Turns';
const modeIcon={read:Eye,edit:Pencil,auto:Zap};

export function Conversation({session,onEarlier,onInspect,onUnqueue,onRevert,onDecide,onRewind,onOpenSession,onCite,onContinueTeam,onResume}:{session:Session;onEarlier?:()=>void;onContinueTeam?:()=>void;onResume?:(id:string)=>void;onInspect:(tab:InspectorTab,path?:string,line?:number)=>void;onUnqueue?:(id:string)=>void;onRevert?:(id:string)=>void;onDecide?:(approval:Approval,allow:boolean,message?:string,always?:boolean)=>void;onRewind?:(id:string)=>void;onOpenSession?:(id:string)=>void;onCite?:(text:string,from:string)=>void}){
 const busy=working(session.messages.at(-1));const {copy}=useWorkspace();
 const [cite,setCite]=useState<{text:string;from:string;x:number;y:number}|null>(null);
 // Selecting text inside a reply offers to copy it, or cite it in the composer as a typed reference. Only a left-button
 // release counts, so a right-click leaves the selection and the browser's own Copy menu alone.
 function onSelect(e:React.MouseEvent){if(!onCite||e.button!==0)return;const sel=window.getSelection();const text=sel?.toString().trim()||'';if(!text||!sel||sel.rangeCount===0){setCite(null);return}const node=sel.anchorNode instanceof Element?sel.anchorNode:sel.anchorNode?.parentElement;const turn=node?.closest('.agent-turn');if(!turn){setCite(null);return}const rect=sel.getRangeAt(0).getBoundingClientRect();const host=(e.currentTarget as HTMLElement).getBoundingClientRect();setCite({text:text.slice(0,20000),from:turn.querySelector('.frontier-author strong')?.textContent||'the agent',x:rect.left-host.left,y:rect.top-host.top})}
 // The first message shown stays put as new ones arrive: a window that slid would drop messages off the top
 // mid-turn and jerk the view. It resets per conversation; "Load earlier" moves it back.
 // Positions count from the conversation's first message, not from the first one loaded: only its tail is here.
 const total=session.message_count??session.messages.length,offset=total-session.messages.length;
 const [from,setFrom]=useState(()=>Math.max(0,total-20));
 useEffect(()=>setFrom(Math.max(0,total-20)),[session.id]);
 const start=Math.min(from,Math.max(0,total-20));
 const shown=session.messages.slice(Math.max(0,start-offset));
 const queue=session.queue||[];
 const [showSummary,setShowSummary]=useState(false);
 const boundary=session.summary?.through;
 return <div className="conversation-thread" onMouseUp={onSelect} style={{position:'relative'}}>
  {cite&&<div className="cite-bar" style={{left:Math.max(0,cite.x),top:Math.max(0,cite.y-30)}} onMouseDown={e=>e.preventDefault()}>
   <button type="button" className="cite-button" onClick={()=>{copy(window.getSelection()?.toString()||cite.text);setCite(null)}}><Copy size={11}/>Copy</button>
   <button type="button" className="cite-button" onClick={()=>{onCite?.(cite.text,cite.from);setCite(null);window.getSelection()?.removeAllRanges()}}><MessageSquare size={11}/>Cite in composer</button>
  </div>}
  {start>0&&<button className="history-more" onClick={()=>{const next=Math.max(0,start-20);setFrom(next);if(next<offset)onEarlier?.()}}>Load earlier messages</button>}
  {shown.map(message=><div key={message.id} className={message.id===boundary?'':undefined}>{message.role==='user'
   ?<section className="conversation-turn"><div className="user-message"><span className="message-author">You{message.midturn?" · while it worked":""}</span>{onRewind&&!busy&&<button className="rewind-button" title="Edit this message and resend it; later messages are removed and the folder is put back to how it was before it" onClick={()=>onRewind(message.id)}><Pencil size={11}/>Edit from here</button>}<p>{message.content.split('\n\nREFERENCED CONTEXT')[0].split('\n\nAttached for context')[0]}</p>{!!message.context?.length&&<div className="context-chips read">{message.context.map((c,i)=><span key={i}>{c.kind==='file'?<FileText size={10}/>:c.kind==='terminal'?<Terminal size={10}/>:<GitCompareArrows size={10}/>}{c.label||c.path||c.kind}{c.start?`:${c.start}${c.end&&c.end!==c.start?`-${c.end}`:''}`:''}</span>)}</div>}<time dateTime={message.created_at}>{sentAt(message.created_at)}</time></div></section>
   :<AgentMessage message={message} onInspect={onInspect} onRevert={onRevert} approvals={(session.approvals||[]).filter(a=>a.message_id===message.id)} onDecide={onDecide} onOpenSession={onOpenSession} onContinueTeam={message.id===session.messages.at(-1)?.id?onContinueTeam:undefined} onResume={message.id===session.messages.at(-1)?.id&&onResume?()=>onResume(message.id):undefined}/>}
   {message.id===boundary&&session.summary&&<div className="compact-note"><button onClick={()=>setShowSummary(v=>!v)}><FoldVertical size={13}/>{session.summary.count} earlier messages compacted by {session.summary.model_name}. The agent now sees this summary instead.<ChevronRight size={12} className={showSummary?'expanded-chevron':''}/></button>{showSummary&&<div className="compact-summary"><MarkdownOutput text={session.summary.text}/></div>}</div>}</div>)}
  {queue.map((q,i)=><section className="conversation-turn queued" key={q.id}><div className="user-message"><span className="message-author"><Clock size={11}/> {q.held?'Held: goes with your next message':`Queued ${i+1} of ${queue.length} · ${modeLabels[q.mode]}`}</span><p>{q.content}</p>{onUnqueue&&<button className="icon-button" aria-label="Remove from queue" title="Remove from queue" onClick={()=>onUnqueue(q.id)}><X size={12}/></button>}</div></section>)}
 </div>;
}

/** What a finished turn cost: time, tokens in and out, money when the model has rates, and how many agents it took. */
function turnStats(m:Message){
 const parts:string[]=[];
 const seconds=m.finished_at?Math.round((new Date(m.finished_at).getTime()-new Date(m.created_at).getTime())/1000):0;
 if(seconds>2)parts.push(duration(m.created_at,m.finished_at));
 if(m.input_tokens!=null||m.output_tokens!=null)parts.push(`${compact(m.input_tokens||0)} in · ${compact(m.output_tokens||0)} out`);
 if(m.cost)parts.push(money(m.cost)); // 0 is a subscription turn: covered, not worth a line.
 const attempts=m.routing?.attempts?.length||0;
 if(attempts>1)parts.push(`${attempts} attempts`);
 return parts.join(' · ');
}
const compact=(n:number)=>n>=1000?`${(n/1000).toFixed(n>=10000?0:1)}k`:String(n);
const sentAt=(at:string)=>new Date(at).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});

/** What a tool asked to do, in one line the user can judge: the command, the file, or the arguments. */
function describeInput(tool:string,input:Record<string,unknown>){const s=(k:string)=>typeof input[k]==='string'?input[k] as string:'';return s('command')||s('file_path')||s('path')||s('url')||s('pattern')||s('query')||(Object.keys(input).length?JSON.stringify(input).slice(0,400):tool)}
/** agent-stack's independent review of the team's staged work, and whether it was committed. */
function Verified({v,running}:{v:TeamVerified;running:boolean}){
 const text={sealing:'sealing the changes for review',reviewing:`${v.reviewer} is reviewing ${v.files??''} changed files`,GO:`${v.reviewer} gave GO`,
  'NO-GO':`${v.reviewer} gave NO-GO: ${v.findings?.length??0} finding${v.findings?.length===1?'':'s'}`,committed:`${v.reviewer} gave GO · committed ${v.commit?.slice(0,10)} (${v.files} files, local only)`,
  failed:`not reviewed: ${v.error}`,nothing:'no changes to review'}[v.status];
 const busy=running&&(v.status==='sealing'||v.status==='reviewing');
 return <div className={`team-verified ${v.status}`}>{busy?<LoaderCircle size={11} className="spin"/>:v.status==='committed'||v.status==='GO'?<Check size={11}/>:<AlertTriangle size={11}/>}
  <span><strong>Verified delivery</strong> · {text}</span>
  {v.findings?.length?<ul>{v.findings.map(f=><li key={f.id}><code>{f.id}</code> {f.severity}: {f.impact}</li>)}</ul>:null}</div>;
}
/** The lead's plan and every worker's progress, while a team turn runs and after it ends. */
function TeamCard({team,running,onOpenSession,onContinue}:{team:TeamState;running:boolean;onOpenSession?:(id:string)=>void;onContinue?:()=>void}){
 const label=team.status==='done'?'finished':running?{planning:'planning the work',working:'workers are on it',reviewing:'reviewing the results',fixing:'sending fixes back'}[team.status]:'stopped';
 return <div className={`team-card ${team.status}`}>
  <div className="team-head"><Users size={14}/><strong>{team.lead} leads a team</strong><small>{label}</small></div>
  {team.summary&&<p>{team.summary}</p>}
  {team.tasks.length>0&&<ol className="team-tasks">{team.tasks.map(t=><li key={t.id} className={t.status}>
   <span className={`team-status ${t.status}`}>{running&&(t.status==='working'||t.status==='fixing')?<LoaderCircle size={11} className="spin"/>:t.status==='done'?<Check size={11}/>:t.status==='failed'?<AlertTriangle size={11}/>:<Clock size={11}/>}</span>
   <div><strong>{t.title}</strong><small>{t.model_name||'unassigned'}{t.adversary?' · adversarial check':t.cross_review?' · cross-model review':''}{t.merge?` · ${t.merge.startsWith('conflict')?'conflict on merge':t.merge}`:''}{t.changed?.length?` · ${t.changed.length} file${t.changed.length===1?'':'s'}`:''}</small>{t.report&&t.status!=='working'&&<p>{t.report.slice(0,240)}{t.report.length>240?'…':''}</p>}</div>
   {t.session_id&&onOpenSession&&<button className="icon-button" title="Open this worker's session" aria-label="Open worker session" onClick={()=>onOpenSession(t.session_id!)}><ExternalLink size={12}/></button>}
  </li>)}</ol>}
  {team.verified&&<Verified v={team.verified} running={running}/>}
  {onContinue&&<button className="team-continue" title="Run the unfinished tasks again with the same lead and plan; finished tasks stay done" onClick={onContinue}><Users size={12}/>Continue the team</button>}
 </div>;
}
function AgentMessage({message,onInspect,onRevert,approvals=[],onDecide,onOpenSession,onContinueTeam,onResume}:{message:Message;onContinueTeam?:()=>void;onResume?:()=>void;onInspect:(tab:InspectorTab,path?:string,line?:number)=>void;onRevert?:(id:string)=>void;approvals?:Approval[];onDecide?:(approval:Approval,allow:boolean,message?:string,always?:boolean)=>void;onOpenSession?:(id:string)=>void}){
 const running=message.status==='running';
 const replyAt=running?message.created_at:message.finished_at||message.created_at;
 const status=running?`Working · ${duration(message.created_at,null)}`:[message.status!=='complete'?message.status:'',turnStats(message)].filter(Boolean).join(' · ');
 const ModeIcon=modeIcon[(message.mode||'edit') as Mode];
 const changes=message.changes||[];const {copy}=useWorkspace();
 return <div className={`agent-turn ${running?'working':''}`}>
  <div className="frontier-author">
   <span className="frontier-spark">{running?<LoaderCircle size={14} className="spin"/>:'✳'}</span>
   <strong>{message.model_name||'Agent'}</strong>
   <span className="agent-mode-badge" title={modeLabels[(message.mode||'edit') as Mode]}><ModeIcon size={12}/>{modeLabels[(message.mode||'edit') as Mode]}</span>{message.routing?.effort&&<span className="agent-mode-badge" title="Reasoning effort for this turn">{message.routing.effort} effort</span>}
   <small>{status&&<>{status} · </>}<time dateTime={replyAt}>{sentAt(replyAt)}</time></small>
  </div>
  {message.switched_from&&<div className="handover-note"><ArrowRightLeft size={13}/>Took over from {message.switched_from}. It was given this conversation and the project folder.</div>}
  {message.routing?.mode==='adaptive'&&message.routing.chosen&&<div className="routing-note" title={message.routing.requirements?.reason}>
   <span>Adaptive</span>{message.routing.attempts&&message.routing.attempts.length>1
    ?message.routing.attempts.map((a,i)=><span key={a.id+i}>{i>0&&' → '}<strong>{a.name}</strong>{a.outcome!=='completed'&&<em> · {a.outcome}</em>}</span>)
    :<><strong>{message.routing.chosen.name}</strong><em> · {message.routing.chosen.because}</em></>}
  </div>}
  {message.routing?.mode==='manual'&&!!message.routing.fallbacks&&<div className="routing-note">
   <span>Adaptive fallback</span>{message.routing.attempts?.map((a,i)=><span key={a.id+i}><strong>{a.name}</strong><em> · {a.outcome}</em></span>)}
   <strong>→ {message.model_name}</strong>
  </div>}
  {message.team&&<TeamCard team={message.team} running={running} onOpenSession={onOpenSession} onContinue={onContinueTeam&&(message.status==='cancelled'||message.status==='failed'||message.status==='interrupted')&&message.team.tasks.some(t=>t.status!=='done')?onContinueTeam:undefined}/>}
  {running&&approvals.filter(a=>a.kind==='question').map(a=><QuestionCard key={a.id} approval={a} asker={message.model_name||'The agent'} onAnswer={(text)=>onDecide?.(a,text!==null,text??undefined)}/>)}
  {running&&approvals.filter(a=>a.kind!=='question').map(a=><div key={a.id} className="approval-card" role="alertdialog" aria-label={`${a.tool_name} needs permission`}><ShieldQuestion size={16}/><div><strong>{message.model_name} wants to run {a.tool_name}</strong><code>{describeInput(a.tool_name,a.input)}</code><small>Allowed once; the turn continues either way. Nothing happens until you answer.</small></div><div className="approval-actions"><button className="primary" onClick={()=>onDecide?.(a,true)}>Allow</button>{a.rule&&<button title={`Allow this now, and from now on let "${a.rule}" run without asking in this project. Remove it in Project settings.`} onClick={()=>onDecide?.(a,true,undefined,true)}>Always allow {a.rule}</button>}<button onClick={()=>onDecide?.(a,false)}>Deny</button></div></div>)}
  {message.status==='interrupted'&&!message.team&&onResume&&<div className="handover-note"><AlertTriangle size={13}/>Frontier closed while this turn was running.<button onClick={onResume}>Resume turn</button></div>}
  {running
   ?<div className="agent-working-caption">{message.routing?.status==='choosing'?'Adaptive is choosing an agent for this message.':message.team?'The team is working. Each task runs in its own session; open one from the card to watch it.':'Reading the project and working in it. The reply appears when the agent finishes.'}</div>
   :message.content&&<div className="inline-build"><MarkdownOutput text={message.content} onFile={(p,l)=>onInspect('Files',p,l)}/><button type="button" className="reply-copy" title="Copy the whole reply as Markdown" onClick={()=>copy(message.content)}><Copy size={12}/>Copy</button></div>}
  {changes.length>0&&<div className={`changed-summary ${message.reverted_at?'reverted':''}`}>
   <button onClick={()=>onInspect('Changes')}><FileCode2 size={14}/>{changes.length} file{changes.length===1?'':'s'} changed<ChevronRight size={13}/></button>
   {message.reverted_at?<span className="reverted-badge"><Undo2 size={12}/>Reverted</span>:onRevert&&!running&&<button className="revert-button" title={message.checkpoint?'Put every file this turn touched back exactly as it was, from the repository checkpoint':'Write back what each changed file held before this turn'} onClick={()=>onRevert(message.id)}><Undo2 size={12}/>Revert this turn</button>}
   <div>{changes.slice(0,8).map(c=><button key={c.id} onClick={()=>onInspect('Changes',c.path)}><span className={c.status==='added'?'file-added':c.status==='removed'?'file-modified':'file-modified'}>{c.status[0].toUpperCase()}</span>{c.path}</button>)}</div>
  </div>}
  {message.status==='failed'&&<div className="thread-alert"><AlertTriangle size={16}/><div><strong>This turn stopped.</strong><p>{message.error}</p></div></div>}
  {message.status==='cancelled'&&<div className="thread-alert"><Square size={15}/><div><strong>Stopped.</strong><p>{message.error}</p></div></div>}
  {!!message.sandbox_blocked?.length&&<div className="sandbox-blocked" title="Frontier's sandbox refused these hosts during the turn. Allow them in Project settings if the task needs them."><ShieldQuestion size={13}/><span>Sandbox refused network access to {message.sandbox_blocked.join(', ')}</span></div>}
  {message.status==='complete'&&!changes.length&&message.mode!=='read'&&<div className="thread-completion"><Check size={15}/><span>No files changed.</span></div>}
 </div>;
}

/** An agent asked something mid-turn and is waiting: pick a suggested answer or write one. */
function QuestionCard({approval,asker,onAnswer}:{approval:Approval;asker:string;onAnswer:(text:string|null)=>void}){
 const [text,setText]=useState(''),[sent,setSent]=useState(false);
 const question=String(approval.input.question||''),options=Array.isArray(approval.input.options)?(approval.input.options as unknown[]).map(String):[];
 const answer=(value:string|null)=>{if(sent)return;setSent(true);onAnswer(value)};
 return <div className="approval-card question-card" role="alertdialog" aria-label={`${asker} asks a question`}><MessageCircleQuestion size={16}/><div>
  <strong>{asker} asks</strong><p>{question}</p>
  {options.length>0&&<div className="question-options">{options.map(o=><button key={o} disabled={sent} onClick={()=>answer(o)}>{o}</button>)}</div>}
  <form className="question-answer" onSubmit={e=>{e.preventDefault();if(text.trim())answer(text.trim())}}><textarea aria-label="Your answer" rows={2} placeholder="Or write an answer…" value={text} disabled={sent} onChange={e=>setText(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();if(text.trim())answer(text.trim())}}}/>
   <div className="approval-actions"><button className="primary" type="submit" disabled={sent||!text.trim()}>Answer</button><button type="button" disabled={sent} onClick={()=>answer(null)}>Let it decide</button></div></form>
  <small>The turn is paused until you answer. “Let it decide” tells the agent to use its judgement and say what it assumed.</small>
 </div></div>;
}
