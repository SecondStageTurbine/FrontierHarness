import {useEffect} from 'react';
import {useQuery,useQueryClient} from '@tanstack/react-query';
import {useWorkspace} from './context';
import {api} from '../lib/api';
import {working,type Session} from '../types';
import {apiUrl} from '../lib/environment';

/** One conversation, kept live while a turn is running.
 *
 * The turn happens in a subprocess, so the only way to see it move is the event stream; the
 * conversation itself is re-read whenever something arrives. Polling stays underneath as the
 * recovery path, because a dropped stream must not leave a finished turn looking unfinished.
 * `runningElsewhere` is the sidebar's word that a turn started without this view, from a Slack
 * message or an automation, so a conversation opened while idle still starts following it.
 * Only the last `tail` messages are asked for: a conversation of thousands is megabytes, and it is re-read
 * on every live event. `message_count` on the answer says how many there are; a larger `tail` reads further back.
 */
export function useLiveSession(projectId?:string,sessionId?:string,runningElsewhere=false,tail=200){
 const {tenant,path}=useWorkspace();const client=useQueryClient();
 const route=`/projects/${projectId}/sessions/${sessionId}`;
 const resource=`${route}?tail=${tail}`;
 // While a longer tail loads, the shorter one of the same conversation stays on screen.
 const query=useQuery({queryKey:['tenant',tenant?.id,resource],queryFn:({signal})=>api.get<Session>(path(resource),signal),enabled:!!tenant&&!!projectId&&!!sessionId,placeholderData:prev=>prev?.id===sessionId?prev:undefined});
 const live=working(query.data?.messages.at(-1))||runningElsewhere;
 useEffect(()=>{
  if(!tenant||!projectId||!sessionId||!live)return;
  let alive=true,timer:ReturnType<typeof setTimeout>|undefined;
  const refresh=()=>{if(alive)void client.invalidateQueries({queryKey:['tenant',tenant.id,resource]})};
  const stream=new EventSource(apiUrl(path(`${route}/events`)));
  // Polling is the recovery path: it runs only after three seconds without an event from the stream.
  let quiet:ReturnType<typeof setTimeout>;
  const poll=()=>{refresh();quiet=setTimeout(poll,3000)};
  quiet=setTimeout(poll,3000);
  stream.onmessage=()=>{clearTimeout(quiet);quiet=setTimeout(poll,3000);if(!timer)timer=setTimeout(()=>{timer=undefined;refresh()},160)};
  stream.addEventListener('done',()=>{stream.close();refresh();
   // The agent wrote to the folder directly, so the file tree is stale the moment a turn ends.
   void client.invalidateQueries({queryKey:['tenant',tenant.id,`/projects/${projectId}/files`]});
   void client.invalidateQueries({queryKey:['tenant',tenant.id,`/projects/${projectId}/sessions`]})});
  return()=>{alive=false;stream.close();clearTimeout(quiet);if(timer)clearTimeout(timer)};
 },[tenant?.id,projectId,sessionId,live,resource]);
 return query;
}

