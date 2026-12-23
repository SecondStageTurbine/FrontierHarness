"""A session listening to Slack: a new message becomes a turn, and the finished reply goes to its thread."""
import asyncio
from urllib.parse import parse_qs

import httpx
import pytest

from backend import slack_listen
from backend.store import uid
from tests.harness import setup_store, open_project


class Runner:
    def __init__(self, store):
        self.store, self.sent = store, []

    def busy(self, tenant_id, session_id):
        return False

    def agents(self, tenant_id):
        return [model for model in self.store.list(tenant_id, 'models')
                if model['provider'] in ('claude_cli', 'codex_cli', 'opencode_cli', 'gemini_cli') and model.get('enabled', True)]

    def send(self, tenant_id, project_id, session_id, content, model_id, mode, unattended=False):
        self.sent.append((content, model_id, mode))
        session = self.store.get(tenant_id, 'sessions', session_id)
        session['messages'] += [{'id': uid(), 'role': 'user', 'content': content}, {'id': uid(), 'role': 'assistant', 'content': '', 'status': 'running'}]
        return self.store.put(tenant_id, 'sessions', session)


def test_a_message_becomes_a_turn_and_the_reply_goes_to_its_thread(tmp_path):
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXC_TOKEN': 'xoxc-1', 'SLACK_MCP_XOXD_TOKEN': 'xoxd-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'agent-chat', 'user': 'UME', 'anyone': False, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    posted = []
    history = [{'ts': '101.0', 'user': 'UME', 'text': 'run the tests'},
               {'ts': '102.0', 'user': 'UOTHER', 'text': 'someone else'},          # Not the user's, and anyone is off.
               {'ts': '103.0', 'user': 'UME', 'text': 'x', 'bot_id': 'B1'},         # An app's post.
               {'ts': '99.0', 'user': 'UME', 'text': 'before listening began'}]

    def slack(request):
        assert request.headers['authorization'] == 'Bearer xoxc-1' and request.headers['cookie'] == 'd=xoxd-1'
        method, params = request.url.path.rsplit('/', 1)[1], {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if method == 'chat.postMessage':
            posted.append(params)
        return httpx.Response(200, json={'ok': True, 'messages': history if method == 'conversations.history' else []})

    async def tick():
        headers = slack_listen.credentials(store, 'tenant-a')
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']), client, headers)

    asyncio.run(tick())
    assert len(runner.sent) == 1 and 'run the tests' in runner.sent[0][0]
    asyncio.run(tick())  # Still running: nothing posted, nothing new started.
    assert not posted and len(runner.sent) == 1
    s = store.get('tenant-a', 'sessions', session['id'])
    s['messages'][-1].update(status='complete', content='All 12 passed.')
    store.put('tenant-a', 'sessions', s)
    asyncio.run(tick())
    assert posted == [{'channel': 'C1', 'thread_ts': '101.0', 'text': '🤖 Frontier: All 12 passed.'}]
    asyncio.run(tick())  # Nothing newer than the handled message.
    assert len(runner.sent) == 1 and not store.get('tenant-a', 'sessions', session['id'])['slack'].get('pending')

    def follow_through(reply):  # The turn Frontier starts after a Slack reply, to do the work it named.
        s = store.get('tenant-a', 'sessions', session['id'])
        s['slack']['follow'] = {'ts': '101.0', 'user': 'UME', 'after': s['messages'][-1]['id']}
        s['messages'] += [{'id': uid(), 'role': 'user', 'content': 'Do it.', 'auto_continue': True, 'unattended': True},
                          {'id': uid(), 'role': 'assistant', 'content': '', 'status': 'running'}]
        store.put('tenant-a', 'sessions', s)
        asyncio.run(tick())
        assert len(posted) == before and len(runner.sent) == 1  # Running: nothing yet.
        s = store.get('tenant-a', 'sessions', session['id'])
        s['messages'][-1].update(status='complete', content=reply)
        store.put('tenant-a', 'sessions', s)
        asyncio.run(tick())
    before = len(posted)
    follow_through('PR 696 is ready for review at 2e657dd6.')
    assert posted[-1] == {'channel': 'C1', 'thread_ts': '101.0', 'text': '🤖 Frontier: PR 696 is ready for review at 2e657dd6.'}
    before = len(posted)
    follow_through('Nothing to do.')
    assert len(posted) == before and not store.get('tenant-a', 'sessions', session['id'])['slack'].get('follow')



def test_nothing_to_do_never_reaches_slack(tmp_path):
    """Frontier's follow-up signal is not an answer: it is posted to no thread, whichever turn says it."""
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'agent-chat', 'user': 'UME', 'anyone': True, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    posted, history = [], []

    def slack(request):
        method, params = request.url.path.rsplit('/', 1)[1], {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if method == 'chat.postMessage':
            posted.append(params)
        return httpx.Response(200, json={'ok': True, 'messages': history if method == 'conversations.history' else []})

    def tick():
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
                await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']), client, slack_listen.credentials(store, 'tenant-a'))
        asyncio.run(run())

    def answer(ts, reply, midturn=()):
        history[:] = [{'ts': ts, 'user': 'UOTHER', 'text': 'release 16 needs your approvals'}]
        tick()
        s = store.get('tenant-a', 'sessions', session['id'])
        s['slack']['midturn'] = [{'ts': t, 'user': 'UNC'} for t in midturn]
        s['messages'][-1].update(status='complete', content=reply)
        s['slack'].pop('follow', None)
        store.put('tenant-a', 'sessions', s)
        tick()

    answer('101.0', 'nothing to do', midturn=['150.0'])  # Said to a person, and to a message handed in mid-turn.
    assert posted == []
    answer('102.0', '**Nothing to do.**')
    assert posted == []
    answer('103.0', 'Nothing to do. PR 7 waits on review.')  # The rest is the answer.
    assert posted[-1]['text'] == '🤖 Frontier: <@UOTHER> PR 7 waits on review.'
    answer('104.0', 'Nothing to do with the deploy; the test is flaky.')
    assert posted[-1]['text'].endswith('Nothing to do with the deploy; the test is flaky.')
    s = store.get('tenant-a', 'sessions', session['id']); s['slack']['midturn'] = [{'ts': '150.0', 'user': 'UNC'}]
    assert asyncio.run(slack_listen.reply(store, 'tenant-a', s, '150.0', 'nothing to do')) == {'ok': True} and len(posted) == 2


def test_a_stale_copy_from_the_tick_never_overwrites_newer_turns(tmp_path):
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXC_TOKEN': 'xoxc-1', 'SLACK_MCP_XOXD_TOKEN': 'xoxd-1'}})
    reply, follow = uid(), uid()
    session['slack'] = {'channel': 'C1', 'name': 'agent-chat', 'user': 'UME', 'anyone': False, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0',
                        'follow': {'ts': '101.0', 'user': 'UME', 'after': reply}}
    session['messages'] = [{'id': reply, 'role': 'assistant', 'content': 'Sent.', 'status': 'complete'},
                           {'id': uid(), 'role': 'user', 'content': 'Do it.', 'auto_continue': True},
                           {'id': follow, 'role': 'assistant', 'content': '', 'status': 'running'}]
    stale = store.put('tenant-a', 'sessions', session)
    # Meanwhile the follow-through finished and the next message started its turn.
    newer = store.get('tenant-a', 'sessions', session['id'])
    newer['messages'][-1].update(status='complete', content='Done.')
    newer['messages'] += [{'id': uid(), 'role': 'user', 'content': 'next'}, {'id': uid(), 'role': 'assistant', 'content': '', 'status': 'running'}]
    store.put('tenant-a', 'sessions', newer)

    async def tick():
        headers = slack_listen.credentials(store, 'tenant-a')
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'ok': True, 'messages': []}))) as client:
            await slack_listen.step(store, runner, 'tenant-a', stale, client, headers)
    asyncio.run(tick())
    saved = store.get('tenant-a', 'sessions', session['id'])['messages']
    assert len(saved) == 5 and saved[2]['status'] == 'complete'


def test_other_peoples_thread_replies_count_but_the_users_own_never_do(tmp_path):
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'ao', 'user': 'UME', 'anyone': True, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    posted = []
    thread = [{'ts': '50.0', 'thread_ts': '50.0', 'user': 'UME', 'text': 'old parent', 'latest_reply': '102.0'},
              {'ts': '101.0', 'thread_ts': '50.0', 'user': 'UME', 'text': 'what the agent posted as me'},
              {'ts': '102.0', 'thread_ts': '50.0', 'user': 'UNELSON', 'text': 'Nelson: please re-run the import'}]

    def slack(request):
        method, params = request.url.path.rsplit('/', 1)[1], {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if method == 'chat.postMessage':
            posted.append(params)
        return httpx.Response(200, json={'ok': True, 'messages': thread[:1] if method == 'conversations.history' else thread if method == 'conversations.replies' else []})

    async def tick():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']), client, slack_listen.credentials(store, 'tenant-a'))

    asyncio.run(tick())
    assert len(runner.sent) == 1 and 're-run the import' in runner.sent[0][0]
    s = store.get('tenant-a', 'sessions', session['id'])
    s['messages'][-1].update(status='complete', content='**Done**, see [the run](https://x.test/1).')
    store.put('tenant-a', 'sessions', s)
    asyncio.run(tick())
    assert posted[0]['thread_ts'] == '50.0' and posted[0]['text'] == '🤖 Frontier: <@UNELSON> *Done*, see <https://x.test/1|the run>.'
    asyncio.run(tick())
    assert len(runner.sent) == 1


def test_named_slack_model_uses_nearest_connected_sol_and_reports_substitution(tmp_path):
    store = setup_store(tmp_path / 'state'); runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.delete('tenant-a', 'models', 'codex_cli')
    store.put('tenant-a', 'models', {'id': 'sol6', 'name': 'Codex Sol 6', 'provider': 'codex_cli',
                                     'model_name': 'gpt-6-sol', 'enabled': True})
    store.put('tenant-a', 'models', {'id': 'sol55', 'name': 'Codex Sol 5.5', 'provider': 'codex_cli',
                                     'model_name': 'gpt-5.5-sol', 'enabled': True})
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'ao', 'user': 'UME', 'anyone': True,
                        'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    posted = []
    history = [{'ts': '101.0', 'user': 'UOTHER', 'text':
                'Run a fresh S13 review on gpt-5.6-sol from a plain Codex CLI session, then P9 the same way, or both on Claude after 12:10.'}]

    def slack(request):
        method, params = request.url.path.rsplit('/', 1)[1], {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if method == 'chat.postMessage':
            posted.append(params)
        return httpx.Response(200, json={'ok': True, 'messages': history if method == 'conversations.history' else []})

    async def tick():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']),
                                    client, slack_listen.credentials(store, 'tenant-a'))

    asyncio.run(tick())
    assert len(runner.sent) == 1 and runner.sent[0][1] == 'sol6'
    s = store.get('tenant-a', 'sessions', session['id'])
    s['messages'][-1].update(status='complete', content='Review complete.')
    store.put('tenant-a', 'sessions', s)
    asyncio.run(tick())
    assert 'gpt-5.6-sol' in posted[0]['text'] and 'gpt-6-sol' in posted[0]['text']


def test_named_slack_model_uses_exact_connected_model_and_plain_text_keeps_adaptive(tmp_path):
    store = setup_store(tmp_path / 'state'); runner = Runner(store)
    models = runner.agents('tenant-a')
    assert slack_listen.requested_agent('Please use gpt-5.6-sol for this review.', models)['id'] == 'codex_cli'
    assert slack_listen.requested_agent('Do not use Claude; use gpt-5.6-sol.', models)['id'] == 'codex_cli'
    assert slack_listen.requested_agent('Run the tests.', models) is None


def test_adaptive_slack_handoff_pins_codex_and_waits_for_the_review(tmp_path):
    store = setup_store(tmp_path / 'state'); runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'reviews', 'user': 'UME', 'anyone': True,
                        'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    posted = []
    history = [{'ts': '101.0', 'user': 'UREVIEW', 'text': 'We need a Codex reviewer.'},
               {'ts': '102.0', 'user': 'UREVIEW', 'text': 'Review PR 334 and report in this thread.'}]

    def slack(request):
        method, params = request.url.path.rsplit('/', 1)[1], {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if method == 'chat.postMessage':
            posted.append(params)
        return httpx.Response(200, json={'ok': True, 'messages': history if method == 'conversations.history' else []})

    async def tick():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']),
                                    client, slack_listen.credentials(store, 'tenant-a'))

    asyncio.run(tick())
    pinned = store.get('tenant-a', 'sessions', session['id'])['slack']
    assert not runner.sent and pinned['model_id'] == 'codex_cli' and pinned['pinned_agent']['provider'] == 'codex_cli'
    assert posted == [{'channel': 'C1', 'thread_ts': '101.0',
                       'text': slack_listen.PREFIX + '<@UREVIEW> Switched this Slack conversation to Codex (gpt-5.6-sol). It is ready; send the review.'}]
    asyncio.run(tick())
    assert len(runner.sent) == 1 and runner.sent[0][1] == 'codex_cli' and 'Review PR 334' in runner.sent[0][0]


def test_routed_reviewer_assignment_pins_opus_and_runs_the_same_message(tmp_path):
    store = setup_store(tmp_path / 'state'); runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'models', {'id': 'opus', 'name': 'Claude Opus', 'model_name': 'Opus',
                                    'provider': 'claude_cli', 'enabled': True})
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'reviews', 'user': 'UME', 'anyone': True,
                        'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    text = ('opynTech-platform PR 440 is routed to OpynBuildReviewer (Opus) for first review. '
            'One fix first: edit the PR body only, then reply here when done.')

    def slack(request):
        method = request.url.path.rsplit('/', 1)[1]
        return httpx.Response(200, json={'ok': True, 'messages': [{'ts': '101.0', 'user': 'UREVIEW', 'text': text}]
                                         if method == 'conversations.history' else []})

    async def tick():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']),
                                    client, slack_listen.credentials(store, 'tenant-a'))

    asyncio.run(tick())
    pinned = store.get('tenant-a', 'sessions', session['id'])['slack']
    assert pinned['model_id'] == 'opus' and pinned['pinned_agent']['id'] == 'opus'
    assert len(runner.sent) == 1 and runner.sent[0][1] == 'opus' and text in runner.sent[0][0]


def test_only_explicit_reviewer_handoffs_pin_an_agent(tmp_path):
    store = setup_store(tmp_path / 'state'); runner = Runner(store); models = runner.agents('tenant-a')
    assert slack_listen.requested_handoff('We need a Codex reviewer.', models)['id'] == 'codex_cli'
    assert slack_listen.requested_handoff('Please switch this conversation to Claude.', models)['provider'] == 'claude_cli'
    assert slack_listen.requested_handoff('The writer used Codex for this change.', models) is None


def test_a_person_resolves_to_their_direct_message_and_ambiguous_or_unknown_names_are_refused(tmp_path, monkeypatch):
    store = setup_store(tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': uid(), 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp'}})
    people = [{'id': 'U1', 'name': 'nrivera', 'real_name': 'Nelson Rivera', 'profile': {'display_name': ''}},
              {'id': 'U2', 'name': 'samone', 'real_name': 'Sam One', 'profile': {'display_name': 'Sammy'}},
              {'id': 'U3', 'name': 'sam2', 'real_name': 'Sam Two', 'profile': {'display_name': ''}},
              {'id': 'U4', 'name': 'nelson-old', 'real_name': 'Nelson Gone', 'deleted': True},
              {'id': 'U5', 'name': 'nelson-bot', 'real_name': 'Nelson Bot', 'is_bot': True}]

    scoped, unreadable = [], []

    def slack(request):
        body = parse_qs(request.content.decode(), keep_blank_values=True)
        method = request.url.path.rsplit('/', 1)[1]
        if method == 'users.list':
            first = not body['cursor'][0]  # Two pages, so a match on the last one must still count.
            return httpx.Response(200, json={'ok': True, 'members': people[:2] if first else people[2:],
                                             'response_metadata': {'next_cursor': 'more' if first else ''}})
        if method == 'conversations.open':
            if scoped:
                return httpx.Response(200, json={'ok': False, 'error': 'missing_scope', 'needed': 'im:write'})
            return httpx.Response(200, json={'ok': True, 'channel': {'id': 'D' + body['users'][0]}})
        if method == 'conversations.history':
            return httpx.Response(200, json={'ok': False, 'error': 'missing_scope', 'needed': 'im:history'} if unreadable else {'ok': True, 'messages': []})
        if method == 'conversations.info':
            return httpx.Response(200, json={'ok': True, 'channel': {'id': body['channel'][0], 'user': 'U1'}})
        if method == 'users.info':
            return httpx.Response(200, json={'ok': True, 'user': next(p for p in people if p['id'] == body['user'][0])})
        if method == 'conversations.list':
            if body['types'] == ['im']:
                return httpx.Response(200, json={'ok': True, 'channels': [{'id': 'DOLD', 'user': 'U1'}]})
            return httpx.Response(200, json={'ok': True, 'channels': [{'id': 'C1', 'name': 'general'}]})
        return httpx.Response(200, json={'ok': True, 'user_id': 'UME'})

    real = httpx.AsyncClient
    monkeypatch.setattr(slack_listen.httpx, 'AsyncClient', lambda **kw: real(transport=httpx.MockTransport(slack)))

    def resolve(target):
        return asyncio.run(slack_listen.resolve(store, 'tenant-a', target))

    assert resolve('@nelson') == ('DU1', '@Nelson Rivera', 'UME')  # One word of a full name; the deleted and bot Nelsons are left out.
    assert resolve('@Sammy') == ('DU2', '@Sammy', 'UME')
    assert resolve('DABC1234') == ('DU1', '@Nelson Rivera', 'UME')
    assert resolve('#general') == ('C1', 'general', 'UME')
    with pytest.raises(ValueError, match='More than one person'):
        resolve('@sam')
    with pytest.raises(ValueError, match='No one called'):
        resolve('@neslon')
    # A token that may not open DMs still finds one that exists, says when there is none, and refuses a DM it cannot read.
    scoped.append(True)
    assert resolve('@nelson') == ('DOLD', '@Nelson Rivera', 'UME')
    with pytest.raises(ValueError, match='no direct message with this person yet'):
        resolve('@Sammy')
    unreadable.append(True)
    with pytest.raises(ValueError, match='needs im:history'):
        resolve('@nelson')
    assert slack_listen.place({'name': '@Nelson Rivera'}) == '@Nelson Rivera' and slack_listen.place({'name': 'ao'}) == '#ao'
    prompted = slack_listen.prompt({'name': '@Nelson Rivera', 'channel': 'DU1'}, {'ts': '1.0', 'user': 'U1', 'text': 'hi'})
    assert 'in @Nelson Rivera (DU1)' in prompted and '#@' not in prompted


def test_a_backlog_in_one_thread_becomes_one_turn_with_each_messages_time(tmp_path):
    """Hours of waiting messages, one turn each, answered yesterday's questions all morning: they go in together."""
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXC_TOKEN': 'xoxc-1', 'SLACK_MCP_XOXD_TOKEN': 'xoxd-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'agent-chat', 'user': 'UME', 'anyone': True, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    history = [{'ts': '101.0', 'user': 'UME', 'text': 'tiles?'},
               {'ts': '102.0', 'user': 'UNELSON', 'text': 'logs?', 'thread_ts': '101.0'},
               {'ts': '103.0', 'user': 'UNELSON', 'text': 'build plan?', 'thread_ts': '101.0'},
               {'ts': '104.0', 'user': 'UME', 'text': 'another thread'}]

    def slack(request):
        method = request.url.path.rsplit('/', 1)[1]
        return httpx.Response(200, json={'ok': True, 'messages': history if method == 'conversations.history' else []})

    async def tick():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', store.get('tenant-a', 'sessions', session['id']), client, slack_listen.credentials(store, 'tenant-a'))

    asyncio.run(tick())
    sent = runner.sent[0][0]
    assert len(runner.sent) == 1 and all(t in sent for t in ('tiles?', 'logs?', 'build plan?', '3 messages waited', 'Jan 01 00:01Z'))
    assert 'another thread' not in sent
    s = store.get('tenant-a', 'sessions', session['id'])['slack']
    assert s['since'] == '103.0' and s['pending']['ts'] == '101.0'


def test_a_listening_conversation_hands_its_older_messages_to_archives_and_carries_on(tmp_path, monkeypatch):
    monkeypatch.setattr(slack_listen, 'ROLL_AT', 10)
    monkeypatch.setattr(slack_listen, 'ROLL_KEEP', 4)
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXC_TOKEN': 'xoxc-1', 'SLACK_MCP_XOXD_TOKEN': 'xoxd-1'}})
    session['slack'] = {'channel': 'C1', 'name': 'agent-chat', 'user': 'UME', 'anyone': False, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    session['messages'] = [{'id': f'm{i}', 'role': 'user' if i % 2 == 0 else 'assistant', 'content': f'message {i}', 'status': 'complete',
                            'created_at': f'2026-12-{10 + i // 10:02d}T00:00:00+00:00'} for i in range(25)]
    session['native'] = {'provider': 'claude_cli', 'model_id': 'claude_cli', 'id': 'native-1', 'upto': 25}
    store.put('tenant-a', 'sessions', session)

    def slack(request):
        if request.url.path.endswith('conversations.history'):
            return httpx.Response(200, json={'ok': True, 'messages': [{'ts': '101.0', 'user': 'UME', 'text': 'next job'}]})
        return httpx.Response(200, json={'ok': True, 'messages': []})

    async def tick():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
            await slack_listen.step(store, runner, 'tenant-a', {'id': session['id']}, client, slack_listen.credentials(store, 'tenant-a'))
    asyncio.run(tick())
    live = store.get('tenant-a', 'sessions', session['id'])
    # The last four stay, the new turn lands on them, and the agent's own session still knows where it had read to.
    assert [m['id'] for m in live['messages'][:4]] == ['m21', 'm22', 'm23', 'm24'] and len(live['messages']) == 6
    assert live['native']['upto'] == 4 and live['slack']['pending']['message_id'] == live['messages'][-1]['id']
    archives = sorted((s for s in store.list('tenant-a', 'sessions') if s.get('rolled_from') == session['id']), key=lambda s: s['created_at'])
    assert [len(a['messages']) for a in archives] == [10, 10, 1] and all(a['archived'] and not a.get('slack') for a in archives)
    assert [m['id'] for a in archives for m in a['messages']] == [f'm{i}' for i in range(21)]
    assert archives[0]['name'].endswith('2026-12-10 to 2026-12-10')
    assert store.slack_listeners('tenant-a') == [session['id']]  # The archives never listen.

    # A summary's boundary is never archived away: the agent is sent the summary and what follows it.
    live['messages'] = [{'id': f'n{i}', 'role': 'user', 'content': 'x', 'status': 'complete'} for i in range(12)]
    live['summary'] = {'text': 'Earlier.', 'through': 'n2', 'count': 3}
    rolled = slack_listen.roll_over(store, 'tenant-a', live)
    assert rolled['messages'][0]['id'] == 'n2' and len(rolled['messages']) == 10


def test_a_reply_in_a_thread_that_left_the_latest_messages_still_reaches_the_listener(tmp_path):
    store = setup_store(tmp_path / 'state');runner = Runner(store)
    project, session = open_project(store, runner, 'tenant-a', tmp_path)
    store.put('tenant-a', 'mcp_servers', {'id': 's', 'name': 'slack', 'env': {'SLACK_MCP_XOXP_TOKEN': 'xoxp-1'}})
    # A listener from before threads were followed: it has no 'threads' yet.
    session['slack'] = {'channel': 'C1', 'name': 'd2', 'user': 'UME', 'anyone': True, 'model_id': 'adaptive', 'mode': 'edit', 'since': '100.0'}
    store.put('tenant-a', 'sessions', session)
    root = {'ts': '50.0', 'thread_ts': '50.0', 'user': 'UME', 'text': 'the long thread', 'latest_reply': '102.0'}
    asked = []

    def slack(request):
        method, params = request.url.path.rsplit('/', 1)[1], {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        asked.append((method, params.get('limit'), params.get('ts')))
        if method == 'conversations.history':  # The thread's first message is far back: only the deep look finds it.
            return httpx.Response(200, json={'ok': True, 'messages': [root] if params['limit'] == '999' else []})
        if method == 'conversations.replies' and params['ts'] == '50.0':
            return httpx.Response(200, json={'ok': True, 'messages': [root, {'ts': '102.0', 'thread_ts': '50.0', 'user': 'UNELSON', 'text': 'count accepted on 2852'}]})
        if method == 'conversations.replies':
            return httpx.Response(200, json={'ok': False, 'error': 'thread_not_found'})
        return httpx.Response(200, json={'ok': True, 'messages': []})

    def tick():
        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as client:
                await slack_listen.step(store, runner, 'tenant-a', {'id': session['id']}, client, slack_listen.credentials(store, 'tenant-a'))
        asyncio.run(run())
    tick()
    assert len(runner.sent) == 1 and 'count accepted on 2852' in runner.sent[0][0]
    listen = store.get('tenant-a', 'sessions', session['id'])['slack']
    assert listen['threads'] == ['50.0'] and listen['since'] == '102.0'
    # The deep look happens once, and a followed thread that was deleted never stops the channel being read.
    live = store.get('tenant-a', 'sessions', session['id'])
    live['messages'][-1].update(status='complete', content='nothing to do')
    live['slack']['threads'] = ['50.0', '7.0']
    store.put('tenant-a', 'sessions', live)
    tick(); tick()
    assert sum(1 for method, limit, _ in asked if method == 'conversations.history' and limit == '999') == 1
    assert ('conversations.replies', '200', '7.0') in asked and not store.get('tenant-a', 'sessions', session['id'])['slack'].get('error')
