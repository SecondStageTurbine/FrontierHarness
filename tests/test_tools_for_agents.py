"""Frontier as an MCP server, agents driving a browser, catching up on a project, and first-run detection."""
import asyncio
import io
import json
import subprocess
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from backend import frontier_mcp, gitops, maintenance
from backend.agent import AgentRunner, browser_server
from backend.app import create_app
from backend.broker import AgentResult, agent_argv
from tests.harness import ScriptedAgent, open_project, setup_store, turn
from tests.test_api import setup, agent as connect_agent


class Through:
    """Frontier's MCP client, pointed at a TestClient instead of a port."""
    def __init__(self, client, token):
        self.client, self.token = client, token

    def __call__(self):
        frontier = frontier_mcp.Frontier.__new__(frontier_mcp.Frontier)
        frontier.port, frontier.token, frontier.tenant = '0', self.token, None
        def call(method, path, body=None, timeout=60):
            response = self.client.request(method, '/api'+path, json=body, headers={'X-Frontier-Token': self.token})
            if response.status_code >= 400:
                raise RuntimeError(response.json().get('detail'))
            return response.json()
        frontier.call = call
        return frontier


def rpc(factory, *requests):
    out = io.StringIO()
    frontier_mcp.serve(io.StringIO('\n'.join(json.dumps(r) for r in requests) + '\n'), out, factory)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_frontier_answers_as_an_mcp_server_and_drives_a_conversation(tmp_path):
    with TestClient(create_app(str(tmp_path/'state'), ScriptedAgent(reply='The widget lives in widget.py.')), client=('127.0.0.1', 5000)) as c:
        t = setup(c); a = connect_agent(c, t)
        root = tmp_path/'project'; root.mkdir()
        c.post(f'/api/t/{t}/projects', json={'name': 'Widgets', 'root': str(root)})
        token = (tmp_path/'state'/'mcp-token').read_text(encoding='utf-8')
        program = TestClient(c.app, client=('127.0.0.1', 5000))  # No cookie: only the token signs it in.
        program.portal = c.portal  # The app's own loop; a loop per request ended with the request and cancelled the turn it had started.
        factory = Through(program, token)
        replies = rpc(factory,
                      {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
                      {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                      {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'list_projects', 'arguments': {}}},
                      {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'send_message', 'arguments': {'project': 'widgets', 'message': 'Where is the widget?', 'agent': 'Claude', 'mode': 'read'}}},
                      {'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': 'list_projects', 'arguments': {'workspace': 'nope'}}})
        names = [tool['name'] for tool in replies[1]['result']['tools']]
        assert {'list_projects', 'send_message', 'read_session', 'catch_up', 'project_changes'} <= set(names)
        assert json.loads(replies[2]['result']['content'][0]['text'])[0]['name'] == 'Widgets'
        sent = json.loads(replies[3]['result']['content'][0]['text'])
        assert sent['status'] == 'complete' and sent['content'] == 'The widget lives in widget.py.' and sent['agent'] == 'Claude'
        assert replies[4]['result']['isError'] and 'No workspace named nope' in replies[4]['result']['content'][0]['text']
        # The token is honoured from loopback only; a LAN client with it is still refused.
        remote = TestClient(c.app, client=('192.168.1.20', 5000))
        assert remote.get('/api/tenants', headers={'X-Frontier-Token': token}).status_code == 401
        assert TestClient(c.app, client=('127.0.0.1', 5000)).get('/api/tenants', headers={'X-Frontier-Token': 'wrong'}).status_code == 401


def test_the_agent_gets_a_browser_when_the_project_allows_it(tmp_path):
    project = {'root': str(tmp_path), 'agent_browser': True}
    server = browser_server(project)
    assert server['name'] == 'frontier-browser' and '@playwright/mcp@latest' in server['args'] and '--headless' in server['args']
    assert str(Path(tmp_path)/'.frontier'/'browser') in server['args']
    assert '--headless' not in browser_server({**project, 'agent_browser_visible': True})['args']
    store = setup_store(tmp_path/'state'); folder = tmp_path/'work'; folder.mkdir()
    agent = ScriptedAgent()
    runner = AgentRunner(store, agent)
    p, session = open_project(store, runner, 'tenant-a', folder)
    p['agent_browser'] = True; store.put('tenant-a', 'projects', p)
    asyncio.run(turn(runner, store, 'tenant-a', p, session, 'Check the page.', 'claude_cli', 'edit'))
    assert any(s['name'] == 'frontier-browser' for s in agent.calls[-1]['extras']['mcp_servers'])
    assert 'frontier-browser tools' in agent.calls[-1]['prompt']
    (folder/'.frontier'/'browser').mkdir(parents=True)
    (folder/'.frontier'/'browser'/'page.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    with TestClient(create_app(str(tmp_path/'state2'), ScriptedAgent())) as c:
        t = setup(c)
        pr = c.post(f'/api/t/{t}/projects', json={'name': 'P', 'root': str(folder)}).json()
        shots = c.get(f'/api/t/{t}/projects/{pr["id"]}/browser-shots').json()
        assert [s['name'] for s in shots] == ['page.png']
        assert c.get(f'/api/t/{t}/projects/{pr["id"]}/browser-shot', params={'name': 'page.png'}).content.startswith(b'\x89PNG')
        assert c.get(f'/api/t/{t}/projects/{pr["id"]}/browser-shot', params={'name': '../secret.png'}).status_code in (400, 422)


def test_catch_up_gathers_what_happened_since_a_moment_and_summarises_it(tmp_path):
    prompts = []
    async def respond(config, prompt, mode, root):
        prompts.append((mode, prompt))
        if 'coming back to this project' in prompt:
            return AgentResult('**Since then:** Claude added notes.', 1, 1)
        (Path(root)/'notes.md').write_text('new', encoding='utf-8')
        return AgentResult('Added notes.', 1, 1)
    with TestClient(create_app(str(tmp_path/'state'), ScriptedAgent(respond=respond))) as c:
        t = setup(c); a = connect_agent(c, t)
        root = tmp_path/'project'; root.mkdir()
        if gitops.available():
            subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=root, check=True)
            (root/'a.txt').write_text('a', encoding='utf-8')
            subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@x', 'add', '-A'], cwd=root, check=True)
            subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@x', 'commit', '-q', '-m', 'Start the project'], cwd=root, check=True)
        p = c.post(f'/api/t/{t}/projects', json={'name': 'P', 'root': str(root)}).json()
        before = '2000-01-01T00:00:00Z'
        empty = c.post(f'/api/t/{t}/projects/{p["id"]}/catchup', json={'since': '2999-01-01T00:00:00Z', 'summarize': True}).json()
        assert empty['counts']['turns'] == 0 and empty['summary'] is None and not prompts
        s = c.post(f'/api/t/{t}/projects/{p["id"]}/sessions', json={'name': 'Notes'}).json()
        c.post(f'/api/t/{t}/projects/{p["id"]}/sessions/{s["id"]}/instructions', json={'content': 'Add notes.', 'model_id': a, 'mode': 'edit'})
        for _ in range(100):
            if c.get(f'/api/t/{t}/projects/{p["id"]}/sessions/{s["id"]}').json()['messages'][-1]['status'] != 'running':
                break
            time.sleep(0.05)
        facts = c.post(f'/api/t/{t}/projects/{p["id"]}/catchup', json={'since': before}).json()
        assert facts['counts']['turns'] == 1 and facts['turns'][0]['asked'] == 'Add notes.' and facts['files'] == ['notes.md']
        if gitops.available():
            assert facts['commits'][0]['subject'] == 'Start the project'
        summary = c.post(f'/api/t/{t}/projects/{p["id"]}/catchup', json={'since': before, 'summarize': True}).json()
        assert summary['summary'].startswith('**Since then:**') and prompts[-1][0] == 'read' and 'Add notes.' in prompts[-1][1]


def test_first_run_detection_lists_every_tool_with_its_install_command(monkeypatch):
    async def probe(provider, env=None):
        return '2.1.280 (Claude Code)' if provider == 'claude_cli' else (_ for _ in ()).throw(maintenance.ProviderError('missing'))
    monkeypatch.setattr(maintenance, 'resolve_cli', lambda provider: ['C:/bin/claude.exe'] if provider == 'claude_cli' else (_ for _ in ()).throw(maintenance.ProviderError('missing')))
    monkeypatch.setattr(maintenance, 'probe_cli', probe)
    rows = {r['provider']: r for r in asyncio.run(maintenance.detect())}
    assert rows['claude_cli']['installed'] and rows['claude_cli']['version'] == '2.1.280' and 'sonnet' in rows['claude_cli']['models']
    assert not rows['codex_cli']['installed'] and rows['codex_cli']['install'] == 'npm install -g @openai/codex' and rows['codex_cli']['signin'] == 'codex login'
    assert set(rows) == {'claude_cli', 'codex_cli', 'opencode_cli', 'gemini_cli', 'deepseek_harness'}


def test_the_browser_tools_never_wait_on_an_approval_card(tmp_path):
    server = browser_server({'root': str(tmp_path), 'agent_browser': True})
    for mode in ('read', 'edit', 'auto'):
        argv = agent_argv('claude_cli', ['claude'], 'sonnet', mode, tmp_path, tmp_path/'f', {'mcp_servers': [server], 'mcp_config': 'm.json', 'approval': {'command': ['x'], 'url': 'u', 'token': 't'}})
        assert argv[argv.index('--allowedTools')+1] == 'mcp__frontier-browser'
    assert '--allowedTools' not in agent_argv('claude_cli', ['claude'], 'sonnet', 'edit', tmp_path, tmp_path/'f', {'mcp_servers': []})


def test_agents_can_use_the_users_own_browser_with_its_token_kept_secret(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DESKTOP_PORT', '8765')
    project = {'root': str(tmp_path), 'agent_browser': True, 'agent_browser_mode': 'mine', 'agent_browser_channel': 'msedge'}
    server = browser_server(project, token='tok-123')
    assert '--extension' in server['args'] and server['args'][server['args'].index('--browser')+1] == 'msedge' and '--isolated' not in server['args']
    assert server['env'] == {'PLAYWRIGHT_MCP_EXTENSION_TOKEN': 'tok-123'} and server['trusted']
    # Codex runs the browser's tools unasked, as it does Frontier's own; otherwise `exec` would refuse every one.
    argv = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'edit', tmp_path, tmp_path/'f', {'mcp_servers': [server]})
    assert 'mcp_servers.frontier-browser.default_tools_approval_mode="approve"' in argv
    # Codex's own browser plugins are off for the turn, so it cannot go around the user's browser to one it may not use.
    assert 'plugins.unified-computer-use@openai-bundled.enabled=false' in argv and 'plugins.chrome@openai-bundled.enabled=false' in argv
    assert not any(a.startswith('plugins.') for a in agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'edit', tmp_path, tmp_path/'f', {}))
    with TestClient(create_app(str(tmp_path/'state'), ScriptedAgent())) as c:
        t = setup(c)
        root = tmp_path/'project'; root.mkdir()
        p = c.post(f'/api/t/{t}/projects', json={'name': 'P', 'root': str(root)}).json()
        saved = c.put(f'/api/t/{t}/projects/{p["id"]}/settings', json={'agent_browser': True, 'agent_browser_mode': 'mine', 'agent_browser_token': 'tok-123'}).json()
        assert 'agent_browser_token' not in saved and saved['agent_browser_token_set'] is True
        listed = c.get(f'/api/t/{t}/projects').json()[0]
        assert 'agent_browser_token' not in listed and listed['agent_browser_token_set']
        stored = c.app.state.store.get(t, 'projects', p['id'])
        assert stored['agent_browser_token'] != 'tok-123' and c.app.state.store.decrypt(stored['agent_browser_token']) == 'tok-123'
        extras = c.app.state.runner.extras(t, 'turn-token', 'edit', stored)
        browser = next(s for s in extras['mcp_servers'] if s['name'] == 'frontier-browser')
        assert browser['env']['PLAYWRIGHT_MCP_EXTENSION_TOKEN'] == 'tok-123'
        assert extras['approval']['token'] == 'turn-token'  # The browser's token must not replace the turn's own.
        c.put(f'/api/t/{t}/projects/{p["id"]}/settings', json={'agent_browser_token': 'PLAYWRIGHT_MCP_EXTENSION_TOKEN=tok-456'})
        assert c.app.state.store.decrypt(c.app.state.store.get(t, 'projects', p['id'])['agent_browser_token']) == 'tok-456'  # The whole line, as the extension shows it.
        assert not c.put(f'/api/t/{t}/projects/{p["id"]}/settings', json={'agent_browser_token': ''}).json()['agent_browser_token_set']


def test_codex_runs_workspace_mcp_tools_once_the_turn_may_act_and_one_browser_is_offered(tmp_path, monkeypatch):
    added = {'name': 'github', 'transport': 'stdio', 'command': 'npx', 'args': ['-y', 'github-mcp'], 'env': {}}
    edit = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'edit', tmp_path, tmp_path/'f', {'mcp_servers': [added]})
    read = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'read', tmp_path, tmp_path/'f', {'mcp_servers': [added]})
    assert 'mcp_servers.github.default_tools_approval_mode="approve"' in edit
    assert 'mcp_servers.github.default_tools_approval_mode="approve"' not in read
    store = setup_store(tmp_path/'state')
    store.put('tenant-a', 'mcp_servers', {'id': 'm1', 'name': 'playwright', 'transport': 'stdio', 'command': 'npx', 'args': ['-y', '@playwright/mcp@latest'], 'enabled': True})
    store.put('tenant-a', 'mcp_servers', {'id': 'm2', 'name': 'github', 'transport': 'stdio', 'command': 'npx', 'args': ['-y', 'github-mcp'], 'enabled': True})
    runner = AgentRunner(store, ScriptedAgent())
    names = lambda project: [s['name'] for s in runner.extras('tenant-a', 't', 'edit', project)['mcp_servers']]
    assert names({'root': str(tmp_path), 'agent_browser': True, 'agent_browser_mode': 'mine'}) == ['github', 'frontier-browser']
    assert sorted(names({'root': str(tmp_path)})) == ['github', 'playwright']  # Without the project's browser, the workspace's stays.


def test_agents_in_the_users_browser_keep_to_one_tab():
    # Agents opened a new tab per page (ten in one HUD Energy turn) because they were told to prefer new tabs. Each turn's
    # extension connection also leaves its own Welcome tab, so they now browse in that tab and close it at the end.
    from backend.agent import browser_note
    note = browser_note({'agent_browser': True, 'agent_browser_mode': 'mine'}, '.')
    assert 'Navigate that tab' in note and 'do not open new tabs' in note and 'close that tab' in note
    assert 'open new tabs rather than' not in note
    assert 'leave it open on that page' in note  # A sign-in the user must finish is not closed under them.
    assert 'check the console for errors' in note and 'report what you saw' in note  # The same check as a fresh browser.


def test_a_fresh_browser_can_be_firefox_but_the_users_own_browser_never_is(tmp_path, monkeypatch):
    from backend import agent
    fresh = browser_server({'root': str(tmp_path), 'agent_browser': True, 'agent_browser_channel': 'firefox'})
    assert fresh['args'][fresh['args'].index('--browser')+1] == 'firefox' and '--isolated' in fresh['args']
    mine = browser_server({'root': str(tmp_path), 'agent_browser': True, 'agent_browser_mode': 'mine', 'agent_browser_channel': 'firefox'})
    assert mine['args'][mine['args'].index('--browser')+1] == 'chrome'  # The Playwright extension exists only for Chrome and Edge.
    runs = []
    monkeypatch.setattr(agent, 'FIREFOX_READY', False)
    monkeypatch.setattr('subprocess.run', lambda argv, **kw: runs.append(argv) or type('Done', (), {'returncode': 0})())
    agent.ensure_firefox({'agent_browser': True, 'agent_browser_channel': 'chrome'})
    agent.ensure_firefox({'agent_browser': True, 'agent_browser_mode': 'mine', 'agent_browser_channel': 'firefox'})
    assert runs == []  # Only a fresh Firefox needs Playwright's own build.
    agent.ensure_firefox({'agent_browser': True, 'agent_browser_channel': 'firefox'})
    agent.ensure_firefox({'agent_browser': True, 'agent_browser_channel': 'firefox'})
    assert len(runs) == 1 and runs[0][-2:] == ['install-browser', 'firefox']  # Fetched once per run of Frontier.


def test_codex_launches_a_windows_npx_server_through_cmd(tmp_path, monkeypatch):
    import backend.broker as broker
    monkeypatch.setattr(broker.os, 'name', 'nt')
    monkeypatch.setattr(broker.shutil, 'which', lambda c: r'C:\nodejs\npx.CMD' if c == 'npx' else None)
    added = {'name': 'playwright', 'transport': 'stdio', 'command': 'npx', 'args': ['-y', '@playwright/mcp@latest'], 'env': {}}
    argv = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'auto', tmp_path, tmp_path/'f', {'mcp_servers': [added]})
    assert 'mcp_servers.playwright.command="cmd"' in argv
    assert 'mcp_servers.playwright.args=["/c", "npx", "-y", "@playwright/mcp@latest"]' in argv


def test_agent_browser_is_chosen_per_project_and_never_leaves_the_sandbox(tmp_path, monkeypatch):
    from backend import agent
    monkeypatch.setattr(agent, 'installed_browser', lambda channel: f'/{channel}')
    project = {'root': str(tmp_path), 'agent_browser': True, 'agent_browser_channel': 'msedge'}
    assert '@playwright/mcp@latest' in browser_server(project)['args']
    chosen = {**project, 'agent_browser_engine': 'agent-browser'}
    server = browser_server(chosen, session_id='abcdefghijklmnop')
    assert server['name'] == 'frontier-browser' and server['args'][-2:] == ['agent-browser@latest', 'mcp']
    assert server['env']['AGENT_BROWSER_SESSION'] == 'frontier-abcdefghijkl'
    assert any(a.startswith('plugins.') for a in agent_argv('codex_cli', ['codex'], 'm', 'edit', '.', Path('f'), {'mcp_servers': [server]}))  # Not Codex's own browser.
    assert server['env']['AGENT_BROWSER_SCREENSHOT_DIR'] == str(Path(tmp_path)/'.frontier'/'browser')
    assert server['env']['AGENT_BROWSER_EXECUTABLE_PATH'] == '/msedge' and 'AGENT_BROWSER_HEADED' not in server['env']
    assert browser_server({**chosen, 'agent_browser_visible': True}, session_id='s')['env']['AGENT_BROWSER_HEADED'] == 'true'
    assert '--session frontier-abcdefghijkl console' in agent.browser_note(chosen, '.', 'abcdefghijklmnop')
    for other in ({'agent_browser_mode': 'mine'}, {'agent_browser_channel': 'firefox'}, {'agent_browser': False},
                  {'sandbox': {'network': 'agent'}}, {'sandbox': {'network': 'allowlist', 'allow': ['a.example']}}):
        assert not agent.uses_agent_browser({**chosen, **other})
    monkeypatch.setattr(agent.sandbox, 'supported', lambda: True)
    assert not agent.uses_agent_browser({**chosen, 'sandbox': {'files': True}})


def test_agent_browser_starts_before_the_turn_and_a_failure_falls_back_to_playwright(tmp_path, monkeypatch):
    import subprocess
    from backend import agent
    monkeypatch.setattr(agent, 'installed_browser', lambda channel: '/browser')
    calls, code = [], [0]
    real = subprocess.run
    monkeypatch.setattr(subprocess, 'run', lambda argv, **kw: (calls.append((argv, kw)), subprocess.CompletedProcess(argv, code[0]))[1] if 'agent-browser@latest' in argv else real(argv, **kw))
    store = setup_store(tmp_path/'state'); folder = tmp_path/'work'; folder.mkdir()
    scripted = ScriptedAgent()
    runner = AgentRunner(store, scripted)
    p, session = open_project(store, runner, 'tenant-a', folder)
    p.update(agent_browser=True, agent_browser_engine='agent-browser', agent_browser_channel='msedge'); store.put('tenant-a', 'projects', p)
    asyncio.run(turn(runner, store, 'tenant-a', p, session, 'Check the page.', 'claude_cli', 'edit'))
    browser = next(s for s in scripted.calls[-1]['extras']['mcp_servers'] if s['name'] == 'frontier-browser')
    assert 'agent-browser@latest' in browser['args'] and ' console`' in scripted.calls[-1]['prompt']
    assert 'open' in calls[0][0] and calls[0][1]['stdout'] == subprocess.DEVNULL and calls[0][1]['env']['AGENT_BROWSER_EXECUTABLE_PATH'] == '/browser'
    assert 'close' in calls[-1][0]  # Ends with the turn, so the next turn starts clean.
    calls.clear(); code[0] = 1
    asyncio.run(turn(runner, store, 'tenant-a', p, session, 'Check it again.', 'claude_cli', 'edit'))
    browser = next(s for s in scripted.calls[-1]['extras']['mcp_servers'] if s['name'] == 'frontier-browser')
    assert '@playwright/mcp@latest' in browser['args'] and 'frontier-browser tools (navigate' in scripted.calls[-1]['prompt']
    assert len(calls) == 1  # Nothing started, so nothing to close.


def test_the_users_browser_is_started_outside_the_turn_when_closed(tmp_path, monkeypatch):
    import subprocess
    from backend import agent
    monkeypatch.setattr(agent.os, 'name', 'nt')
    monkeypatch.setenv('PROGRAMFILES', str(tmp_path))
    exe = tmp_path/'Google/Chrome/Application/chrome.exe'; exe.parent.mkdir(parents=True); exe.write_text('')
    started = []
    monkeypatch.setattr(subprocess, 'Popen', lambda argv, **kw: started.append((argv, kw['creationflags'])))
    running = 'INFO: No tasks are running'
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout=running))
    project = {'agent_browser': True, 'agent_browser_mode': 'mine', 'agent_browser_channel': 'chrome'}
    agent.ensure_own_browser(project)
    assert started == [([str(exe)], 0x01000208)]
    running = 'chrome.exe  1234 Console'
    agent.ensure_own_browser(project)
    agent.ensure_own_browser({**project, 'agent_browser_mode': 'fresh'})
    assert len(started) == 1


def test_a_full_browser_is_driven_over_its_debugging_port_on_a_profile_of_its_own(tmp_path, monkeypatch):
    import subprocess
    from backend import agent
    from backend.agent import browser_note, browser_server
    project = {'root': str(tmp_path), 'agent_browser': True, 'agent_browser_mode': 'full', 'agent_browser_channel': 'msedge'}
    server = browser_server(project)
    assert server['args'][server['args'].index('--cdp-endpoint')+1] == agent.FULL_BROWSER and '--extension' not in server['args']
    assert 'Open as many tabs as the task needs' in browser_note(project, '.') and not agent.uses_agent_browser({**project, 'agent_browser_engine': 'agent-browser'})
    monkeypatch.setenv('HARNESS_DATA_DIR', str(tmp_path/'data'))
    monkeypatch.setattr(agent, 'installed_browser', lambda channel: f'{channel}.exe')
    started, up = [], iter([False, True])
    monkeypatch.setattr(agent, 'full_browser_up', lambda: next(up))
    monkeypatch.setattr(subprocess, 'Popen', lambda argv, **kw: started.append(argv))
    agent.ensure_full_browser(project)
    assert started[0][0] == 'msedge.exe' and '--remote-debugging-port=9333' in started[0]
    assert f'--user-data-dir={tmp_path/"data"/"full-browser"}' in started[0]  # Never the user's everyday profile.
    monkeypatch.setattr(agent, 'full_browser_up', lambda: True)
    agent.ensure_full_browser(project)
    agent.ensure_full_browser({**project, 'agent_browser_mode': 'mine'})
    assert len(started) == 1
