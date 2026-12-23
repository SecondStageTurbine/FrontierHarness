"""Resuming a Claude or Codex conversation from the command line: the picker, and the tool's own session continued natively."""
import asyncio
import io
import json
import zipfile
from pathlib import Path

import pytest

from backend import maintenance
from backend.agent import AgentRunner
from backend.broker import AgentResult, ProviderError, agent_argv
from tests.harness import ScriptedAgent, setup_store, turn


def cli_history(home, root):
    claude = home/'.claude'/'projects'/maintenance.claude_slug(root); claude.mkdir(parents=True)
    (claude/'c-uuid.jsonl').write_text('\n'.join(json.dumps(r) for r in [
        {'type': 'user', 'entrypoint': 'cli', 'timestamp': '2026-05-01T10:00:00Z', 'message': {'role': 'user', 'content': 'Fix the widget please.'}},
        {'type': 'assistant', 'timestamp': '2026-05-01T10:00:05Z', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Fixed it.'}]}},
    ]), encoding='utf-8')
    # Frontier's own `claude -p` turns land in the same folder; they are not conversations to resume.
    (claude/'frontier-turn.jsonl').write_text('\n'.join(json.dumps(r) for r in [
        {'type': 'user', 'entrypoint': 'sdk-cli', 'timestamp': '2026-05-03T10:00:00Z', 'message': {'role': 'user', 'content': 'The conversation so far follows.'}},
        {'type': 'assistant', 'timestamp': '2026-05-03T10:00:05Z', 'message': {'role': 'assistant', 'content': 'ok'}},
    ]), encoding='utf-8')
    codex = home/'.codex'/'sessions'/'2026'/'05'/'02'; codex.mkdir(parents=True)
    for name, originator, stamp in (('rollout-a.jsonl', 'codex_cli_rs', '2026-05-02'), ('rollout-exec.jsonl', 'codex_exec', '2026-05-04')):
        (codex/name).write_text('\n'.join(json.dumps(r) for r in [
            {'type': 'session_meta', 'payload': {'id': f'x-{originator}', 'cwd': str(root), 'originator': originator, 'timestamp': f'{stamp}T09:00:00Z'}},
            {'type': 'response_item', 'timestamp': f'{stamp}T09:00:02Z', 'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Add a test.'}]}},
            {'type': 'response_item', 'timestamp': f'{stamp}T09:00:09Z', 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Added one.'}]}},
        ]), encoding='utf-8')


def test_the_picker_lists_conversations_people_had_and_resuming_one_imports_it_once(tmp_path, monkeypatch):
    home = tmp_path/'home'; home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    root = tmp_path/'proj'; root.mkdir()
    cli_history(home, root)
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'p1', 'name': 'P', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    rows = maintenance.cli_conversations(store, 'tenant-a', project)
    assert [(r['source'], r['key'], r['first']) for r in rows] == [('codex', 'x-codex_cli_rs', 'Add a test.'), ('claude', 'c-uuid', 'Fix the widget please.')]
    session = maintenance.resume_cli(store, 'tenant-a', project, 'claude', 'c-uuid')
    assert session['native'] == {'provider': 'claude_cli', 'id': 'c-uuid', 'upto': 2}
    assert maintenance.resume_cli(store, 'tenant-a', project, 'claude', 'c-uuid')['id'] == session['id']
    assert next(r for r in maintenance.cli_conversations(store, 'tenant-a', project) if r['key'] == 'c-uuid')['session_id'] == session['id']


def test_the_same_tool_resumes_its_own_session_and_another_agent_falls_back_to_the_replay(tmp_path, monkeypatch):
    home = tmp_path/'home'; home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    root = tmp_path/'proj'; root.mkdir()
    cli_history(home, root)
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'p1', 'name': 'P', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    session = maintenance.resume_cli(store, 'tenant-a', project, 'claude', 'c-uuid')
    agent = ScriptedAgent()
    async def respond(config, prompt, mode, where):
        return AgentResult('Continued.', 1, 1, session_id='c-uuid-2')
    agent.respond = respond
    runner = AgentRunner(store, agent)
    after = asyncio.run(turn(runner, store, 'tenant-a', project, session, 'Now add docs.', 'claude_cli', 'edit'))
    first = agent.calls[-1]
    assert first['extras']['resume'] == 'c-uuid'
    assert 'Now add docs.' in first['prompt'] and 'Fix the widget please.' not in first['prompt']  # Only what is new.
    assert after['native'] == {'provider': 'claude_cli', 'id': 'c-uuid-2', 'upto': 4}
    asyncio.run(turn(runner, store, 'tenant-a', project, after, 'And a changelog.', 'claude_cli', 'edit'))
    assert agent.calls[-1]['extras']['resume'] == 'c-uuid-2' and 'Now add docs.' not in agent.calls[-1]['prompt']
    # Another agent answers from the replay, and from then on Claude's own session is incomplete, so it replays too.
    later = asyncio.run(turn(runner, store, 'tenant-a', project, after, 'Review it.', 'codex_cli', 'edit'))
    assert 'resume' not in (agent.calls[-1]['extras'] or {}) and 'Fix the widget please.' in agent.calls[-1]['prompt']
    assert later['native']['provider'] == 'codex_cli'  # Codex's own session now holds the whole conversation.
    asyncio.run(turn(runner, store, 'tenant-a', project, later, 'Thanks.', 'claude_cli', 'edit'))
    assert 'resume' not in (agent.calls[-1]['extras'] or {})


def test_a_session_the_tool_cannot_find_falls_back_to_the_replay(tmp_path, monkeypatch):
    home = tmp_path/'home'; home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    root = tmp_path/'proj'; root.mkdir()
    cli_history(home, root)
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'p1', 'name': 'P', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    session = maintenance.resume_cli(store, 'tenant-a', project, 'codex', 'x-codex_cli_rs')
    agent = ScriptedAgent()
    async def respond(config, prompt, mode, where):
        if agent.calls[-1]['extras'].get('resume'):
            raise ProviderError('No conversation found with that id.')
        return AgentResult('Replayed.', 1, 1)
    agent.respond = respond
    after = asyncio.run(turn(AgentRunner(store, agent), store, 'tenant-a', project, session, 'Continue.', 'codex_cli', 'edit'))
    assert after['messages'][-1]['status'] == 'complete' and after['messages'][-1]['content'] == 'Replayed.'
    assert 'Add a test.' in agent.calls[-1]['prompt'] and after['native'] is None


def test_the_same_agent_keeps_one_tool_session_across_a_chat(tmp_path):
    root = tmp_path/'proj'; root.mkdir()
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'p1', 'name': 'P', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    session = store.put('tenant-a', 'sessions', {'id': 's1', 'project_id': 'p1', 'name': 'Chat', 'messages': [], 'commands': [], 'created_at': '2026-01-01T00:00:00Z'})
    agent = ScriptedAgent()
    async def respond(config, prompt, mode, where):
        return AgentResult('Done.', 1, 1, session_id='tool-session')
    agent.respond = respond
    runner = AgentRunner(store, agent)
    after = asyncio.run(turn(runner, store, 'tenant-a', project, session, 'Fix the widget.', 'claude_cli', 'edit'))
    assert 'resume' not in (agent.calls[-1]['extras'] or {})
    assert after['native'] == {'provider': 'claude_cli', 'model_id': 'claude_cli', 'id': 'tool-session', 'upto': 2}
    asyncio.run(turn(runner, store, 'tenant-a', project, after, 'Now add docs.', 'claude_cli', 'edit'))
    assert agent.calls[-1]['extras']['resume'] == 'tool-session' and 'Fix the widget.' not in agent.calls[-1]['prompt']


def test_a_resumed_codex_turn_counts_its_own_tokens_not_the_session_running_total(tmp_path):
    root = tmp_path/'proj'; root.mkdir()
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'p1', 'name': 'P', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    session = store.put('tenant-a', 'sessions', {'id': 's1', 'project_id': 'p1', 'name': 'Chat', 'messages': [], 'commands': [], 'created_at': '2026-01-01T00:00:00Z'})
    totals = iter([(100_000, 500), (230_000, 900)])  # Codex reports its whole session's totals after every turn.
    agent = ScriptedAgent()
    async def respond(config, prompt, mode, where):
        tokens = next(totals)
        return AgentResult('Done.', *tokens, session_id='codex-thread')
    agent.respond = respond
    runner = AgentRunner(store, agent)
    first = asyncio.run(turn(runner, store, 'tenant-a', project, session, 'Fix the widget.', 'codex_cli', 'edit'))
    assert (first['messages'][-1]['input_tokens'], first['messages'][-1]['output_tokens']) == (100_000, 500)
    second = asyncio.run(turn(runner, store, 'tenant-a', project, first, 'Now add docs.', 'codex_cli', 'edit'))
    assert agent.calls[-1]['extras']['resume'] == 'codex-thread'
    assert (second['messages'][-1]['input_tokens'], second['messages'][-1]['output_tokens']) == (130_000, 400)


def test_a_chat_runs_in_its_own_folder_and_resumes_its_tool_session_there(tmp_path):
    root = tmp_path/'Chats'; root.mkdir()
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'c1', 'name': 'Chats', 'kind': 'chats', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    # A chat from before each chat had a folder: its tool session was made in the shared Chats folder.
    session = store.put('tenant-a', 'sessions', {'id': 's1', 'project_id': 'c1', 'name': 'Chat', 'messages': [], 'commands': [], 'created_at': '2026-01-01T00:00:00Z',
                                                 'native': {'provider': 'claude_cli', 'model_id': 'claude_cli', 'id': 'shared-folder-session', 'upto': 0}})
    agent = ScriptedAgent()
    async def respond(config, prompt, mode, where):
        return AgentResult('Done.', 1, 1, session_id='own-folder-session')
    agent.respond = respond
    runner = AgentRunner(store, agent)
    own = root/'.chats'/'s1'
    after = asyncio.run(turn(runner, store, 'tenant-a', project, session, 'Draft the letter.', 'claude_cli', 'edit'))
    # The tool would not find the old session from the new folder, so this one turn replays the conversation.
    assert agent.calls[-1]['root'] == str(own) and 'resume' not in (agent.calls[-1]['extras'] or {})
    assert after['native'] == {'provider': 'claude_cli', 'model_id': 'claude_cli', 'id': 'own-folder-session', 'upto': 2, 'root': str(own)}
    asyncio.run(turn(runner, store, 'tenant-a', project, after, 'Shorter, please.', 'claude_cli', 'edit'))
    assert agent.calls[-1]['root'] == str(own) and agent.calls[-1]['extras']['resume'] == 'own-folder-session'
    assert 'Draft the letter.' not in agent.calls[-1]['prompt']


def test_tools_name_their_session_for_the_next_turn(tmp_path):
    from backend.broker import read_output
    final = tmp_path/'final'; final.write_text('hi', encoding='utf-8')
    # Codex's --json stream (0.175): the session in its first event, usage in its last.
    stream = '\n'.join(json.dumps(e) for e in [
        {'type': 'thread.started', 'thread_id': '01a26b37-4052-7530-9542-65f5e3307975'}, {'type': 'turn.started'},
        {'type': 'item.completed', 'item': {'id': 'item_0', 'type': 'agent_message', 'text': 'done', 'phase': 'final_answer'}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 36054, 'cached_input_tokens': 30720, 'output_tokens': 41}}])
    codex = read_output('codex_cli', 0, stream, '', '', final)
    assert (codex.session_id, codex.text, codex.input_tokens, codex.output_tokens, codex.cached_tokens) == ('01a26b37-4052-7530-9542-65f5e3307975', 'hi', 36054, 41, 30720)
    final.unlink()
    assert read_output('codex_cli', 0, stream, '', '', final).text == 'done'  # No final file: its last message.
    failed = '\n'.join(json.dumps(e) for e in [{'type': 'thread.started', 'thread_id': 'x'}, {'type': 'turn.failed', 'error': {'message': 'The model is not supported.'}}])
    with pytest.raises(ProviderError, match='The model is not supported'):
        read_output('codex_cli', 1, failed, '', '', final)
    final.write_text('hi', encoding='utf-8')
    opencode = read_output('opencode_cli', 0, json.dumps({'type': 'text', 'sessionID': 'ses_1', 'part': {'type': 'text', 'text': 'hi'}}), '', '', final)
    assert opencode.session_id == 'ses_1'
    run = agent_argv('opencode_cli', ['opencode'], 'm', 'auto', tmp_path, final, {'resume': 'ses_1'})
    assert run[run.index('--session')+1] == 'ses_1'
    dsh = agent_argv('deepseek_harness', ['dsh'], 'headless', 'auto', tmp_path, final, {'resume': 'session-1'})
    assert dsh[-3:] == ['--session-id', 'session-1', '-']


def test_resume_spells_itself_for_each_tool(tmp_path):
    claude = agent_argv('claude_cli', ['claude'], 'sonnet', 'edit', tmp_path, tmp_path/'f', {'resume': 'abc'})
    assert claude[claude.index('--resume')+1] == 'abc'
    codex = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'read', tmp_path, tmp_path/'f', {'resume': 'abc'})
    assert codex[codex.index('exec'):codex.index('exec')+3] == ['exec', '--json', 'resume'] and codex[-2:] == ['abc', '-']
    assert 'sandbox_mode="read-only"' in codex and '-C' not in codex
    auto = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'auto', tmp_path, tmp_path/'f', {'resume': 'abc'})
    assert '--dangerously-bypass-approvals-and-sandbox' in auto and not any(a.startswith('sandbox_mode') for a in auto)
    fresh = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'read', tmp_path, tmp_path/'f')
    assert fresh[fresh.index('exec')+1] == '--json'


def test_subscription_limits_read_both_plans_and_back_off_when_refused(tmp_path, monkeypatch):
    home = tmp_path/'home'; (home/'.claude').mkdir(parents=True); (home/'.codex').mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False); monkeypatch.delenv('CODEX_HOME', raising=False)
    (home/'.claude'/'.credentials.json').write_text(json.dumps({'claudeAiOauth': {'accessToken': 'c'}}), encoding='utf-8')
    (home/'.codex'/'auth.json').write_text(json.dumps({'tokens': {'access_token': 'x'}}), encoding='utf-8')
    calls = []
    def fetch(url, headers):
        calls.append(url)
        if 'anthropic' in url:
            return None, 'rate limited', 120
        return {'plan_type': 'pro', 'rate_limit': {'primary_window': {'used_percent': 11, 'limit_window_seconds': 604800, 'reset_at': 1790528925}, 'secondary_window': None}}, None, None
    monkeypatch.setattr(maintenance, 'fetch_json', fetch); monkeypatch.setattr(maintenance, 'LIMITS_CACHE', {})
    claude, codex = maintenance.subscription_limits()
    assert claude['error'] == 'rate limited' and codex['plan'] == 'pro' and codex['limits'][0]['label'] == 'Week' and codex['limits'][0]['percent'] == 11
    maintenance.subscription_limits(force=True)
    assert sum('anthropic' in u for u in calls) == 1 and sum('chatgpt' in u for u in calls) == 2  # A refusal is waited out, even on refresh.


def test_a_claude_chat_export_joins_the_picker_and_resumes_as_a_transcript(tmp_path, monkeypatch):
    home = tmp_path/'home'; home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    root = tmp_path/'proj'; root.mkdir()
    store = setup_store(tmp_path/'state')
    project = store.put('tenant-a', 'projects', {'id': 'p1', 'name': 'P', 'root': str(root), 'created_at': '2026-01-01T00:00:00Z'})
    export = [
        {'uuid': 'chat-1', 'name': 'Plan the trip', 'created_at': '2026-06-01T10:00:00Z', 'chat_messages': [
            {'sender': 'human', 'text': 'Plan a trip.', 'content': [{'type': 'text', 'text': 'Plan a trip.'}], 'created_at': '2026-06-01T10:00:00Z',
             'attachments': [{'file_name': 'notes.txt', 'extracted_content': 'Lisbon in May'}]},
            {'sender': 'assistant', 'text': '', 'content': [{'type': 'text', 'text': 'Here is a plan.'}, {'type': 'tool_use', 'name': 'x'}], 'created_at': '2026-06-01T10:00:05Z'},
        ]},
        {'uuid': 'chat-empty', 'name': '', 'created_at': '2026-06-02T10:00:00Z', 'chat_messages': []},
    ]
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, 'w') as z:
        z.writestr('data-123/conversations.json', json.dumps(export))
    assert maintenance.save_chat_export(store, 'tenant-a', zipped.getvalue()) == 1
    with pytest.raises(ValueError):
        maintenance.save_chat_export(store, 'tenant-a', b'{"not": "an export"}')
    rows = maintenance.cli_conversations(store, 'tenant-a', project)
    assert [(r['source'], r['key'], r['name']) for r in rows] == [('claude_chat', 'chat-1', 'Plan the trip')]
    assert maintenance.cli_conversations(store, 'tenant-b', project) == []
    session = maintenance.resume_cli(store, 'tenant-a', project, 'claude_chat', 'chat-1')
    assert session['native'] is None and session['imported_from'] == 'claude_chat'
    assert [m['content'] for m in session['messages']] == ['Plan a trip.\n\n[Attached notes.txt]\nLisbon in May', 'Here is a plan.']
    assert maintenance.resume_cli(store, 'tenant-a', project, 'claude_chat', 'chat-1')['id'] == session['id']
    # A second part of the export adds to the first rather than replacing it.
    part = dict(export[0], uuid='chat-2', name='Second part')
    assert maintenance.save_chat_export(store, 'tenant-a', json.dumps(part).encode()) == 2
