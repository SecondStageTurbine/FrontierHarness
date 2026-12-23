"""A session that listens to one Slack channel or direct message: each new message becomes a turn, and the reply goes back in its thread.

The credentials are the workspace's `slack` MCP server's: a browser session (SLACK_MCP_XOXC_TOKEN with the
`d` cookie in SLACK_MCP_XOXD_TOKEN) or a user token (SLACK_MCP_XOXP_TOKEN). The scheduler calls `tick` every
half minute; a session handles one message at a time, oldest first. It takes top-level messages, and replies in
any thread of the channel from other people when it takes anyone's. The user's own thread replies never count:
they cannot be told apart from what the agent itself posts as the user, and taking them would loop.
"""
import re
import time
from datetime import datetime, timezone

import httpx

from . import adaptive
from .store import now, uid

# PREFIX marks Frontier's machine-posted handoff packets. NC's filter keys on this prefix (or the packet's
# "Ready for PR/CI/merge" header) to pick packets up, and Frontier sessions listening on the channel skip
# prefixed messages so a packet never starts a turn. Change the prefix only together with NC's filter.
PREFIX = '🤖 Frontier: '
NOTHING_TO_DO = re.compile(r'\W*nothing to do\b(?!\s+with)\W*', re.I)  # A follow-through that found no work of its own posts nothing.
# "nothing to do" is Frontier's own signal, never an answer: agents that see it in the history start replying it to
# people, and a sender in Slack reads it as a reply to their message. A reply that is only that is never posted anywhere.
ONLY_NOTHING = re.compile(r'\W*nothing to do\W*$', re.I)
ROLL_AT = 1000  # Messages at which a listening conversation hands its older ones to an archive.
ROLL_KEEP = 300  # Messages it keeps when it does.
THREADS_KEPT = 10  # Threads a listener goes on reading after their first message has left the channel's latest 50.
NOTE_AFTER = 90  # Seconds a handed-in message may go unanswered before the sender is told it waits on a long step.
MODEL_CUE = re.compile(r'\b(?:use|using|with|via|on|ask)\s+|\bmodel\s*[:=]\s*', re.I)
ROUTED_ASSIGNMENT_CUE = re.compile(r'\b(?:is|was|has\s+been)\s+routed\s+to\s+', re.I)
HANDOFF_CUE = re.compile(
    r'\b(?P<need>need|want)\s+(?:(?:a|an|the)\s+)?|'
    r'\b(?P<switch>switch|route)(?:\s+(?:me|us|this|the|session|conversation|review))*\s+to\s+', re.I)
MODEL_IDENTIFIER = re.compile(r'^(?:gpt-\d+(?:\.\d+)?-[a-z0-9]+(?:[.-][a-z0-9]+)*|claude-[a-z0-9]+(?:[.-][a-z0-9]+)*|gemini-[a-z0-9]+(?:[.-][a-z0-9]+)*)', re.I)
GPT_VERSION = re.compile(r'^gpt-(\d+)(?:\.(\d+))?-([a-z0-9]+(?:[.-][a-z0-9]+)*)$', re.I)
PROVIDER_REQUESTS = {'codex cli': 'codex_cli', 'claude code': 'claude_cli', 'open code': 'opencode_cli',
                     'codex': 'codex_cli', 'claude': 'claude_cli', 'opencode': 'opencode_cli', 'gemini': 'gemini_cli'}


def credentials(store, tenant_id):
    server = next((s for s in store.list(tenant_id, 'mcp_servers') if s.get('name') == 'slack' and s.get('enabled') is not False), None)
    env = (server or {}).get('env') or {}
    token = env.get('SLACK_MCP_XOXC_TOKEN') or env.get('SLACK_MCP_XOXP_TOKEN')
    if not token:
        raise ValueError('Add the Slack MCP server under Settings → MCP servers, with its tokens, first.')
    return {'Authorization': f'Bearer {token}', **({'Cookie': f'd={env["SLACK_MCP_XOXD_TOKEN"]}'} if env.get('SLACK_MCP_XOXD_TOKEN') and env.get('SLACK_MCP_XOXC_TOKEN') else {})}


async def call(client, headers, method, **params):
    response = await client.post(f'https://slack.com/api/{method}', headers=headers, data=params)
    body = response.json()
    if not body.get('ok'):
        needed = f' (the token needs {body["needed"]})' if body.get('needed') else ''
        raise ValueError(f'Slack {method}: {body.get("error", response.status_code)}{needed}')
    return body


async def post(store, tenant_id, channel, text):
    """One top-level message in a channel, as the Slack MCP server's identity; Slack's own error is raised as it is."""
    async with httpx.AsyncClient(timeout=20) as client:
        return await call(client, credentials(store, tenant_id), 'chat.postMessage', channel=channel, text=text)


def place(listen):
    """How a listened-to conversation reads: #channel, or @person for a direct message."""
    return listen['name'] if listen['name'].startswith('@') else f'#{listen["name"]}'


async def person_named(client, headers, name):
    """The one person with this username, display name or full name; one word of a full name counts if nobody matches whole."""
    wanted = name.casefold()
    exact, partial, cursor = [], [], ''
    while True:
        page = await call(client, headers, 'users.list', limit='200', cursor=cursor)
        for person in page['members']:
            if person.get('deleted') or person.get('is_bot'):
                continue
            names = {n.casefold() for n in (person.get('name', ''), person.get('real_name', ''), person.get('profile', {}).get('display_name', ''))}
            if wanted in names:
                exact.append(person)
            elif any(wanted in n.split() for n in names):
                partial.append(person)
        cursor = page.get('response_metadata', {}).get('next_cursor')
        if not cursor:
            break
    found = exact or partial
    if not found:
        raise ValueError(f'No one called @{name} in this Slack workspace.')
    if len(found) > 1:
        raise ValueError(f'More than one person matches @{name}: ' + ', '.join(f'{p.get("real_name") or p["name"]} ({p["id"]})' for p in found[:5]) + '. Use their ID.')
    return found[0]


async def dm_with(client, headers, user):
    """The DM with this person. Opening one posts nothing; a token that may not open them can still find one that exists."""
    try:
        return (await call(client, headers, 'conversations.open', users=user))['channel']['id']
    except ValueError as exc:
        if 'missing_scope' not in str(exc):
            raise
    cursor = ''
    while True:
        page = await call(client, headers, 'conversations.list', types='im', limit='1000', cursor=cursor)
        for c in page['channels']:
            if c.get('user') == user:
                return c['id']
        cursor = page.get('response_metadata', {}).get('next_cursor')
        if not cursor:
            raise ValueError('You have no direct message with this person yet, and this Slack token cannot start one. Message them in Slack first.')


async def direct_message(client, headers, target):
    """@name, a user ID or a DM ID → the DM's (id, @name), once its messages are known to be readable."""
    if target.startswith('@'):
        person = await person_named(client, headers, target[1:].strip())
    else:
        user = (await call(client, headers, 'conversations.info', channel=target))['channel']['user'] if target[0] == 'D' else target
        person = (await call(client, headers, 'users.info', user=user))['user']
    channel = await dm_with(client, headers, person['id'])
    await call(client, headers, 'conversations.history', channel=channel, limit='1')  # A token that cannot read it fails here, not every 30 seconds after.
    return channel, '@' + (person.get('profile', {}).get('display_name') or person.get('real_name') or person['name'])


async def resolve(store, tenant_id, channel):
    """A channel ID or #name, or a person as @name, user ID or DM ID → (id, name, the token's own user ID)."""
    headers = credentials(store, tenant_id)
    wanted = channel.strip().lstrip('#')
    async with httpx.AsyncClient(timeout=20) as client:
        me = (await call(client, headers, 'auth.test'))['user_id']
        if wanted.startswith('@') or re.fullmatch(r'[DUW][A-Z0-9]{6,}', wanted):
            return (*await direct_message(client, headers, wanted), me)
        cursor = ''
        while True:
            page = await call(client, headers, 'conversations.list', types='public_channel,private_channel', exclude_archived='true', limit='1000', cursor=cursor)
            for c in page['channels']:
                if wanted in (c['id'], c['name']):
                    return c['id'], c['name'], me
            cursor = page.get('response_metadata', {}).get('next_cursor')
            if not cursor:
                raise ValueError(f'No channel {channel} that you are in. For a direct message, write @name.')


def wanted(message, listen):
    """A new message a person wrote: top level from the user, or from anyone else when the session takes anyone's."""
    reply = message.get('thread_ts', message['ts']) != message['ts']
    return (not message.get('bot_id') and not message.get('subtype') and message.get('text', '').strip()
            and not message['text'].startswith((PREFIX.strip(), ':robot_face: Frontier:'))  # Slack stores the emoji by name.
            and float(message['ts']) > float(listen['since'])
            and (message.get('user') != listen['user'] if reply else True)
            and (listen.get('anyone') or message.get('user') == listen['user']))


def slack_markup(text):
    """The agent writes Markdown; Slack's own markup bolds with one asterisk and links as <url|label>."""
    text = re.sub(r'\*\*(.+?)\*\*', r'*\1*', text)
    return re.sub(r'\[([^\]]+)\]\((https?://[^)\s]+)\)', r'<\2|\1>', text)


def _agent_from_tail(tail, agents):
    """A leading configured name, model identifier, or agent family in some text."""
    labels = sorted({label for agent in agents for label in (agent.get('model_name'), agent.get('name')) if label},
                    key=len, reverse=True)
    tail = re.sub(r'^(?:the\s+)?(?:model\s+)?', '', tail, count=1, flags=re.I)
    requested = next((label for label in labels if tail.casefold().startswith(label.casefold())
                      and (len(tail) == len(label) or not re.match(r'[\w/-]', tail[len(label)]))), None)
    if requested is None:
        requested = next((label for label in PROVIDER_REQUESTS if tail.casefold().startswith(label)
                          and (len(tail) == len(label) or not re.match(r'[\w/-]', tail[len(label)]))), None)
    if requested is None:
        identifier = MODEL_IDENTIFIER.match(tail)
        requested = identifier.group() if identifier else None
    if not requested:
        return None
    exact = next((agent for agent in agents if requested.casefold() in
                  (agent.get('model_name', '').casefold(), agent.get('name', '').casefold())), None)
    if exact:
        return {**exact, 'requested_model': requested}
    provider = PROVIDER_REQUESTS.get(requested.casefold())
    if provider:
        matches = [agent for agent in agents if agent.get('provider') == provider]
        if matches:
            chosen = next((agent for agent in matches if agent.get('online') is not False), matches[0])
            return {**chosen, 'requested_model': requested}
    target = GPT_VERSION.fullmatch(requested)
    if target:
        wanted = (int(target[1]), int(target[2] or 0))
        same_line = []
        for agent in agents:
            candidate = GPT_VERSION.fullmatch(agent.get('model_name', '')) if agent.get('provider') == 'codex_cli' else None
            if candidate and candidate[3].casefold() == target[3].casefold():
                same_line.append(((int(candidate[1]), int(candidate[2] or 0)), agent))
        if same_line:
            newer = [(version, agent) for version, agent in same_line if version >= wanted]
            chosen = min(newer, key=lambda item: item[0])[1] if newer else max(same_line, key=lambda item: item[0])[1]
            return {**chosen, 'requested_model': requested}
    return None


def requested_agent(text, agents):
    """Use an explicit model request in the Slack text; prefer the next connected GPT of the same line."""
    for cue in MODEL_CUE.finditer(text):
        if re.search(r"(?:don't|do not|never)\s*$", text[max(0, cue.start()-12):cue.start()], re.I):
            continue
        if selected := _agent_from_tail(text[cue.end():], agents):
            return selected
    return None


def routed_assignment(text, agents):
    """A routing notice with work in the same message pins and uses its assigned agent now."""
    for cue in ROUTED_ASSIGNMENT_CUE.finditer(text):
        tail = text[cue.end():]
        if selected := _agent_from_tail(tail, agents):
            return selected
        role = re.match(r'^[^()\r\n]{1,80}\(([^()\r\n]{1,80})\)', tail)
        if role and (selected := _agent_from_tail(role.group(1), agents)):
            return selected
    return None


def requested_handoff(text, agents):
    """A request for a reviewer/agent switch, which pins later Slack messages to that agent."""
    for cue in HANDOFF_CUE.finditer(text):
        tail = text[cue.end():]
        selected = _agent_from_tail(tail, agents)
        if not selected:
            continue
        if cue.group('need'):
            requested_at = tail.casefold().find(selected['requested_model'].casefold())
            rest = tail[requested_at + len(selected['requested_model']):]
            if not re.match(r'\s+(?:reviewer|agent)\b', rest, re.I):
                continue
        return selected
    return None


def posted(ts):
    """When a Slack message was sent, and how long ago: a backlog is answered as one, not as news."""
    age = max(0, time.time() - float(ts))
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime('%b %d %H:%MZ') + (f', {age / 3600:.0f} h ago' if age >= 3600 else f', {age // 60:.0f} min ago')


def batched(messages):
    """Messages that waited in one thread (Frontier busy or closed) become one turn: one per turn cost a turn and a
    reply each, hours late, for questions long since answered."""
    if len(messages) == 1:
        return messages[0]
    return {**messages[-1], 'text': f'{len(messages)} messages waited here while Frontier was busy or closed. Answer them together in '
            'one reply; one already dealt with needs a line saying so and where it stands now, not a full answer.\n\n' +
            '\n\n'.join(f'<@{m.get("user")}> ({posted(m["ts"])}):\n{m["text"]}' for m in messages)}


def prompt(listen, message, midturn=False):
    thread = message.get('thread_ts', message['ts'])
    where = f'a reply in the thread {thread} of' if thread != message['ts'] else 'a message in'
    head = f'A Slack message, {where} {place(listen)} ({listen["channel"]}), from <@{message.get("user")}>, sent {posted(message["ts"])}:\n\n{message["text"]}\n\n'
    if midturn:
        return (head + 'It arrived while you were working. Answer it now with the slack_reply tool, thread_ts '
                f'"{thread}": what you are on and when it will be done, or whatever it asks. Then carry on, changing course if it '
                f'asks you to. To mention anyone write <@USERID>. Never post a new top-level message in {place(listen)}.')
    return (head +
            'Act on it. Your final reply in this turn is posted back to the message\'s Slack thread for you, already '
            'mentioning the sender. To mention anyone else write <@USERID>; a plain @name notifies no one. '
            f'so do not post it yourself, and never post a new top-level message in {place(listen)}. Never answer a person with '
            '"nothing to do": that is only for Frontier\'s own follow-up check, and the sender reads it as your answer.')


def mention_of(listen, user):
    return f'<@{user}> ' if user and user != listen['user'] else ''


async def fresh_messages(client, headers, listen):
    """The messages not taken yet, oldest first.

    The channel's history lists top-level messages only; a reply is found through its thread's first message. The
    latest 50 of those are read here. A thread that runs for days drops out of them (one with 346 replies had its
    first message 152nd, and every reply in it went unseen for two days), so the threads this conversation last took
    messages from, in listen['threads'], are read by name as well."""
    history = (await call(client, headers, 'conversations.history', channel=listen['channel'], limit='50')).get('messages', [])
    candidates = list(history)
    if listen.get('anyone'):
        for parent in history:
            if float(parent.get('latest_reply') or 0) > float(listen['since']):
                thread = await call(client, headers, 'conversations.replies', channel=listen['channel'], ts=parent['ts'], oldest=listen['since'], limit='200')
                candidates += [m for m in thread.get('messages', []) if m['ts'] != parent['ts']]
        for ts in listen.get('threads') or []:
            if ts in {parent['ts'] for parent in history}:
                continue
            try:
                thread = await call(client, headers, 'conversations.replies', channel=listen['channel'], ts=ts, oldest=listen['since'], limit='200')
            except (ValueError, httpx.HTTPError):
                continue  # A thread since deleted must not stop the channel being read.
            candidates += [m for m in thread.get('messages', []) if m['ts'] != ts]
    return sorted((m for m in candidates if wanted(m, listen)), key=lambda m: float(m['ts']))


async def react(client, headers, listen, message):
    try:
        await call(client, headers, 'reactions.add', channel=listen['channel'], timestamp=message['ts'], name='eyes')
    except ValueError:
        pass  # Already reacted, or reactions are off: the acknowledgement is a nicety.


def followed(listen, thread):
    """The threads a listener reads by name, with `thread` now first: the last THREADS_KEPT it took a message from."""
    return [thread, *(t for t in listen.get('threads') or [] if t != thread)][:THREADS_KEPT]


async def recent_threads(client, headers, listen):
    """For a listener from before threads were followed, asked once: the threads replied to most recently among the
    channel's last 999 top-level messages, so one already out of the latest 50 is picked up again."""
    older = (await call(client, headers, 'conversations.history', channel=listen['channel'], limit='999')).get('messages', [])
    return [m['ts'] for m in sorted((m for m in older if m.get('latest_reply')), key=lambda m: -float(m['latest_reply']))[:THREADS_KEPT]]


def minutes_since(stamp):
    try:
        started = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
        return max(0, int((datetime.now(timezone.utc) - started).total_seconds() // 60))
    except ValueError:
        return None


async def still_unanswered(store, tenant_id, session, client, headers):
    """A handed-in message the agent has not answered after a while: it is inside one long step (a build), and reads
    the message only when that step ends. The sender hears so once, rather than nothing."""
    listen = session['slack']
    late = [e for e in listen.get('midturn') or [] if not e.get('answered') and not e.get('noted') and time.time() - e.get('at', 0) > NOTE_AFTER]
    if not late:
        return
    running = next((m for m in reversed(session['messages']) if m['role'] == 'assistant' and m['status'] == 'running'), {})
    for entry in late:
        await call(client, headers, 'chat.postMessage', channel=listen['channel'], thread_ts=entry['ts'],
                   text=PREFIX + f'{mention_of(listen, entry.get("user"))}{running.get("model_name") or "The agent"} is mid-step '
                   f'(working {minutes_since(running.get("created_at"))} min) and has your message; it answers when this step finishes.')
    session = store.get(tenant_id, 'sessions', session['id'])
    for entry in session['slack'].get('midturn') or []:
        if entry['ts'] in {e['ts'] for e in late}:
            entry['noted'] = True
    store.put(tenant_id, 'sessions', session)


async def during(store, runner, tenant_id, session, client, headers):
    """A turn is running. A Claude turn is handed each new message, to answer in its thread at once and carry on;
    otherwise each gets 👀 and is taken, in order, when the turn ends. The 👀 is the whole acknowledgement: a line per
    waiting message filled busy threads with "your message is queued" notes."""
    await still_unanswered(store, tenant_id, session, client, headers)
    session = store.get(tenant_id, 'sessions', session['id'])
    handing = True
    for message in await fresh_messages(client, headers, session['slack']):
        if message['ts'] in (session['slack'].get('acked') or []):
            handing = False  # Already waiting; anything after it waits behind it, so the order holds.
            continue
        listen = session['slack']
        thread = message.get('thread_ts', message['ts'])
        await react(client, headers, listen, message)
        if handing and runner.inject(tenant_id, session['id'], prompt(listen, message, midturn=True)):
            session = store.get(tenant_id, 'sessions', session['id'])
            session['slack']['since'] = message['ts']
            session['slack'].setdefault('midturn', []).append({'ts': thread, 'user': message.get('user'), 'at': time.time()})
        else:
            handing = False
            session = store.get(tenant_id, 'sessions', session['id'])
            # Uncapped: a cap below the backlog dropped the oldest note, so every tick re-noted one message. step()
            # prunes it to the messages still waiting when the turn ends.
            session['slack']['acked'] = (session['slack'].get('acked') or []) + [message['ts']]
        session['slack']['threads'] = followed(session['slack'], thread)
        store.put(tenant_id, 'sessions', session)


async def reply(store, tenant_id, session, thread_ts, text):
    """The agent answers a Slack thread from inside its turn: only a thread this conversation was handed."""
    listen = session.get('slack') or {}
    threads = {e['ts']: e for e in listen.get('midturn') or []}
    if listen.get('pending'):
        threads.setdefault(listen['pending']['ts'], listen['pending'])
    entry = threads.get(thread_ts)
    if not listen.get('channel') or entry is None:
        raise ValueError(f'This conversation was not handed a Slack thread {thread_ts}.')
    if ONLY_NOTHING.match(text or ''):
        return {'ok': True}  # Frontier's own signal, not an answer: the sender would read it as one.
    async with httpx.AsyncClient(timeout=20) as client:
        await call(client, credentials(store, tenant_id), 'chat.postMessage', channel=listen['channel'], thread_ts=thread_ts,
                   text=(PREFIX + mention_of(listen, entry.get('user')) + slack_markup(text))[:39000])
    session = store.get(tenant_id, 'sessions', session['id'])
    for e in session['slack'].get('midturn') or []:
        if e['ts'] == thread_ts:
            e['answered'] = True
    store.put(tenant_id, 'sessions', session)
    return {'ok': True}


def follow_through(session):
    """The turn Frontier started after a Slack reply, to do the work it named: its reply goes to the same thread."""
    follow = session['slack'].get('follow') or {}
    ids = [m['id'] for m in session['messages']]
    if follow.get('after') not in ids:
        return None
    rest = session['messages'][ids.index(follow['after']) + 1:]
    if len(rest) >= 2 and rest[0]['role'] == 'user' and rest[0].get('auto_continue'):
        return {'ts': follow['ts'], 'user': follow.get('user'), 'message_id': rest[1]['id'], 'follow': True}
    return None


def roll_over(store, tenant_id, session):
    """A conversation that listens to Slack never ends, and it is one record: every turn read and saved all of it, and
    every viewer was sent all of it, until one of 13,000 messages stalled the backend. Past ROLL_AT messages the older
    ones move to archived conversations of at most ROLL_AT each, and this one carries on with its last ROLL_KEEP: same
    conversation, same folder, same agent session. Nothing an agent is sent changes, because the cut never passes the
    summary's boundary. The archives are written first, so a crash between the two saves duplicates and never loses."""
    messages = session.get('messages') or []
    if len(messages) < ROLL_AT:
        return session
    cut = len(messages) - ROLL_KEEP
    through = (session.get('summary') or {}).get('through')
    cut = min([cut] + [i for i, m in enumerate(messages) if m['id'] == through])
    if cut <= 0:
        return session
    day = lambda m: (m.get('created_at') or '')[:10]
    for start in range(0, cut, ROLL_AT):
        part = messages[start:min(start + ROLL_AT, cut)]
        store.put(tenant_id, 'sessions', {'id': uid(), 'project_id': session['project_id'], 'name': f'{session["name"]} · {day(part[0])} to {day(part[-1])}',
                                          'messages': part, 'commands': [], 'created_at': part[0].get('created_at') or now(),
                                          'updated_at': part[-1].get('created_at') or now(), 'archived': True, 'auto_named': False, 'rolled_from': session['id']})
    session['messages'] = messages[cut:]
    if session.get('native'):
        # The agent's own session is told what is new by position; the positions just moved.
        session['native'] = {**session['native'], 'upto': session['native']['upto'] - cut} if session['native'].get('upto', 0) >= cut else None
    store.event(tenant_id, session['id'], 'session.rolled', f'{cut} earlier messages moved to archived conversations named after this one. Find them by searching its name.')
    return store.put(tenant_id, 'sessions', session)


async def step(store, runner, tenant_id, session, client, headers):
    # A tick lists every session first, then waits on Slack for each in turn, so the copy it hands in can be minutes
    # old. Saving that copy wiped a finished turn and the next one's message, leaving Slack waiting on a turn forever.
    session = store.get(tenant_id, 'sessions', session['id'])
    listen = session['slack']
    if not listen.get('pending') and listen.get('follow'):
        listen['pending'] = follow_through(session)
        if listen['pending'] is None and runner.busy(tenant_id, session['id']):
            return await during(store, runner, tenant_id, session, client, headers)  # The follow-through may still be starting.
        listen.pop('follow')
        store.put(tenant_id, 'sessions', session)
    pending = listen.get('pending')
    if pending:
        reply_message = next((m for m in session['messages'] if m['id'] == pending['message_id']), None)
        if reply_message and reply_message.get('status') == 'running':
            return await during(store, runner, tenant_id, session, client, headers)
        text = (reply_message or {}).get('content') or ''
        done = bool(reply_message) and reply_message.get('status') == 'complete'
        silent = done and bool(ONLY_NOTHING.match(text) or (pending.get('follow') and NOTHING_TO_DO.match(text)))
        if done and not silent:
            text = NOTHING_TO_DO.sub('', text, count=1) if NOTHING_TO_DO.match(text) else text  # "nothing to do. PR 7 waits on…": the rest is the answer.
        if not reply_message or reply_message.get('status') != 'complete':
            text = f'the turn {(reply_message or {}).get("status", "was lost")}' + (f': {reply_message["error"]}' if reply_message and reply_message.get('error') else '') + (f'\n\n{text}' if text else '')
        requested = pending.get('requested_model')
        if requested:
            used = pending.get('selected_model')
            if reply_message and reply_message.get('model_id') and reply_message['model_id'] != pending.get('selected_model_id'):
                used = reply_message.get('model_name') or used
            if used and requested.casefold() != used.casefold():
                text = f'Requested {requested}; used {used}, the available model selected for this turn.\n\n{text}'
        if not silent:
            await call(client, headers, 'chat.postMessage', channel=listen['channel'], thread_ts=pending['ts'], text=(PREFIX + mention_of(listen, pending.get('user')) + slack_markup(text))[:39000])
        for extra in listen.get('midturn') or []:
            # Handed in mid-turn but never answered with slack_reply: the turn's reply answers it too.
            if not silent and not extra.get('answered') and extra['ts'] != pending['ts']:
                await call(client, headers, 'chat.postMessage', channel=listen['channel'], thread_ts=extra['ts'], text=(PREFIX + mention_of(listen, extra.get('user')) + slack_markup(text))[:39000])
        session = store.get(tenant_id, 'sessions', session['id'])
        for key in ('pending', 'midturn'):
            session['slack'].pop(key, None)
        if not pending.get('follow') and reply_message:
            session['slack']['follow'] = {'ts': pending['ts'], 'user': pending.get('user'), 'after': reply_message['id']}
        session['slack']['error'] = None
        store.put(tenant_id, 'sessions', session)
        return
    if runner.busy(tenant_id, session['id']):
        return await during(store, runner, tenant_id, session, client, headers)
    if listen.get('anyone') and 'threads' not in listen:
        threads = await recent_threads(client, headers, listen)
        session = store.get(tenant_id, 'sessions', session['id'])
        listen = session['slack']
        listen['threads'] = threads
        store.put(tenant_id, 'sessions', session)
    fresh = await fresh_messages(client, headers, listen)
    session = store.get(tenant_id, 'sessions', session['id'])  # Read again after waiting on Slack, before saving.
    if fresh:
        session = roll_over(store, tenant_id, session)  # Idle, with a turn about to start: the one moment nothing else holds this conversation.
    listen = session['slack']
    if not fresh:
        if listen.get('error'):
            listen['error'] = None
            store.put(tenant_id, 'sessions', session)
        return
    message = fresh[0]
    thread = message.get('thread_ts', message['ts'])
    if not requested_handoff(message['text'], runner.agents(tenant_id)):
        batch = []
        for m in fresh:  # A prefix only: 'since' is one mark, so a message from another thread ends the batch.
            if m.get('thread_ts', m['ts']) != thread or requested_handoff(m['text'], runner.agents(tenant_id)):
                break
            batch.append(m)
        message = batched(batch)
    listen['since'] = message['ts']
    listen['threads'] = followed(listen, thread)
    listen['acked'] = [t for t in listen.get('acked') or [] if float(t) > float(message['ts'])]
    listen.pop('midturn', None)
    store.put(tenant_id, 'sessions', session)  # Moved past it first, so a message that cannot start is never retried every tick.
    await react(client, headers, listen, message)
    session = store.get(tenant_id, 'sessions', session['id'])
    listen = session['slack']
    agents = runner.agents(tenant_id)
    assignment = routed_assignment(message['text'], agents)
    handoff = None if assignment else requested_handoff(message['text'], agents)
    if handoff:
        listen['model_id'] = handoff['id']
        listen['pinned_agent'] = {key: handoff.get(key) for key in ('id', 'name', 'model_name', 'provider')}
        listen['error'] = None
        store.put(tenant_id, 'sessions', session)
        identity = handoff.get('name') or handoff.get('model_name') or handoff['requested_model']
        model = handoff.get('model_name')
        if model and model.casefold() != identity.casefold():
            identity += f' ({model})'
        thread = message.get('thread_ts', message['ts'])
        await call(client, headers, 'chat.postMessage', channel=listen['channel'], thread_ts=thread,
                   text=(PREFIX + mention_of(listen, message.get('user')) +
                         f'Switched this Slack conversation to {identity}. It is ready; send the review.')[:39000])
        store.event(tenant_id, session['id'], 'slack.handoff', f'Slack switched this conversation to {identity}.')
        return
    selected = assignment or requested_agent(message['text'], agents) or adaptive.asked_for(message['text'], agents)
    if assignment:
        listen['model_id'] = assignment['id']
        listen['pinned_agent'] = {key: assignment.get(key) for key in ('id', 'name', 'model_name', 'provider')}
        listen['error'] = None
        store.put(tenant_id, 'sessions', session)
        identity = assignment.get('name') or assignment.get('model_name') or assignment['requested_model']
        store.event(tenant_id, session['id'], 'slack.assignment', f'Slack routed this message to {identity}.')
    try:
        session = runner.send(tenant_id, session['project_id'], session['id'], prompt(listen, message),
                              selected['id'] if selected else listen['model_id'], listen['mode'], unattended=True)
    except Exception as exc:
        await call(client, headers, 'chat.postMessage', channel=listen['channel'], thread_ts=message.get('thread_ts', message['ts']), text=f'{PREFIX}could not start: {exc}')
        return
    session['slack']['pending'] = {'ts': message.get('thread_ts', message['ts']), 'user': message.get('user'), 'message_id': session['messages'][-1]['id']}
    if selected:
        session['slack']['pending'].update(requested_model=selected['requested_model'],
                                           selected_model=selected['model_name'], selected_model_id=selected['id'])
    session['slack']['error'] = None
    store.put(tenant_id, 'sessions', session)


async def tick(store, runner, tenant_id):
    listening = [{'id': session_id} for session_id in store.slack_listeners(tenant_id)]  # step reads each afresh.
    if not listening:
        return
    try:
        headers = credentials(store, tenant_id)
    except ValueError as exc:
        headers, failure = None, str(exc)
    async with httpx.AsyncClient(timeout=20) as client:
        for session in listening:
            try:
                if not headers:
                    raise ValueError(failure)
                await step(store, runner, tenant_id, session, client, headers)
            except Exception as exc:
                # Shown on the session; the next tick tries again, so a dead token or a network blip recovers on its own.
                session = store.get(tenant_id, 'sessions', session['id'])
                if session.get('slack') and session['slack'].get('error') != str(exc):
                    session['slack']['error'] = str(exc)
                    store.put(tenant_id, 'sessions', session)


def since_now():
    return f'{time.time():.6f}'
