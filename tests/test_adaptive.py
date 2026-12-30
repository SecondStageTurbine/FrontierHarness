"""Adaptive picks the least expensive agent that covers a message, and escalates when it fails."""
import asyncio
import json
from pathlib import Path
import pytest
from backend import adaptive
from backend.adaptive import ADAPTIVE, TaskRequirements
from backend.agent import AgentRunner
from backend.broker import AgentResult, ProviderError, read_output
from backend.schemas import ModelConfig
from tests.harness import ScriptedAgent, open_project, setup_store, turn

# The three agents the specification names, as model rows. Nothing below refers to them by
# provider: the router sees only what each row advertises.
QWEN = {'id': 'qwen', 'name': 'Qwen local', 'provider': 'opencode_cli', 'model_name': 'ollama/qwen3.5:27b'}
CODEX = {'id': 'codex', 'name': 'Codex', 'provider': 'codex_cli', 'model_name': 'gpt-5.6-sol'}
CLAUDE = {'id': 'claude', 'name': 'Claude', 'provider': 'claude_cli', 'model_name': 'opus'}
KEYED = {'id': 'keyed', 'name': 'Keyed', 'provider': 'openai', 'model_name': 'gpt-5.6-terra'}
FLEET = [QWEN, CODEX, CLAUDE, KEYED]


def pick(text, models=FLEET, repo=None):
    requirements = adaptive.heuristic_requirements(text, repo or {'file_count': 40, 'languages': ['.py'], 'flagged': []})
    chosen, ranked = adaptive.choose(requirements, models)
    return requirements, chosen, ranked


@pytest.mark.parametrize('selection,exit_code', [(ADAPTIVE, 1), ('codex_cli', 1), ('codex_cli', 0)])
@pytest.mark.parametrize('has_alternative', [True, False])
def test_codex_account_model_rejection_hands_off_to_any_eligible_agent(tmp_path, selection, exit_code, has_alternative):
    store = setup_store(tmp_path/'state')
    folder = tmp_path/'work'
    folder.mkdir()
    for model in store.list('tenant-a', 'models'):
        if model['id'] == 'codex_cli':
            model['model_name'] = 'gpt-6-sol'
        else:
            model['enabled'] = has_alternative and model['id'] == 'opencode_cli'
        store.put('tenant-a', 'models', model)
    rejection = "The 'gpt-6-sol' model is not supported when using Codex with a ChatGPT account."
    stream = json.dumps({'type': 'turn.failed', 'error': {'message': rejection}})

    async def respond(config, prompt, mode, root):
        if config['id'] == 'codex_cli':
            return read_output('codex_cli', exit_code, stream, '', prompt, tmp_path/'no-final')
        assert mode == 'read'
        assert 'Use Codex to review the project.' in prompt and 'HANDOFF FROM A PREVIOUS AGENT' in prompt
        return AgentResult('Review complete.', 5, 5)

    agent = ScriptedAgent(respond=respond)
    runner = AgentRunner(store, agent)
    project, session = open_project(store, runner, 'tenant-a', folder)
    session = asyncio.run(turn(runner, store, 'tenant-a', project, session, 'Use Codex to review the project.', selection, 'read'))
    reply = session['messages'][-1]
    assert reply['routing']['attempts'][0]['outcome'] == 'model unavailable for this account'
    if has_alternative:
        assert [call['model_id'] for call in agent.calls] == ['codex_cli', 'opencode_cli']
        assert reply['status'] == 'complete' and reply['model_id'] == 'opencode_cli'
        assert reply['routing']['fallbacks'] == 1
    else:
        assert [call['model_id'] for call in agent.calls] == ['codex_cli']
        assert reply['status'] == 'failed' and '/model' in reply['error']


@pytest.mark.parametrize('text,expected', [
    ('Change this button from blue to green.', 'qwen'),
    ('Explain what this function does.', 'qwen'),
    ('Rename this component everywhere it is referenced.', 'codex'),
    ('Add pagination to the customer API.', 'codex'),
    ('Find and fix why this API intermittently returns 500.', 'codex'),
    ('Analyze our system and determine why these services are so tightly coupled.', 'claude'),
    ('Design a zero-downtime migration strategy for this database.', 'claude'),
    ('Review this implementation for architectural and security problems.', 'claude'),
])
def test_the_specified_examples_route_where_the_specification_expects(text, expected):
    requirements, chosen, _ = pick(text)
    assert chosen['id'] == expected, (text, requirements.reason, chosen)


def test_length_is_not_the_signal():
    # Short and hard: security plus ambiguity raise reasoning and review past the cheap agents.
    short, short_pick, _ = pick('Fix authentication.')
    assert short.risk != 'low' and short_pick['id'] != 'qwen'
    # Long and easy: thirty deterministic replacements still read as a simple edit.
    long_text = 'Change the label text ' + ' and '.join(f'from "{i}" to "{i+1}"' for i in range(30)) + '.'
    long_req, long_pick, _ = pick(long_text)
    assert long_req.task_type == 'edit_simple' and long_pick['id'] == 'qwen'


def test_cheapest_sufficient_wins_and_a_keyed_model_is_never_a_candidate():
    _, chosen, ranked = pick('Explain what this function does.')
    assert chosen['cost_class'] == 'free' and chosen['location'] == 'local'
    assert 'keyed' not in {r['id'] for r in ranked}  # Hard requirement: a turn needs an agent loop.
    # Sufficient candidates come first, cheapest to dearest; insufficient ones after.
    assert [r['id'] for r in ranked] == ['qwen', 'codex', 'claude']


def test_a_future_agent_announces_itself_through_its_row_not_the_router():
    coder = {'id': 'future-coder', 'name': 'Future local coder', 'provider': 'opencode_cli', 'model_name': 'ollama/future-coder',
             'capabilities': {'coding': 9, 'debugging': 8, 'repository': 8, 'tool_use': 8, 'instruction_following': 8}}
    _, chosen, _ = pick('Add pagination to the customer API.', FLEET + [coder])
    # Local and free, and now sufficient for implementation work: it beats Codex on cost alone.
    assert chosen['id'] == 'future-coder'
    # The same numbers are refused when they are not capabilities or not 0-10.
    with pytest.raises(ValueError):
        ModelConfig(name='x', provider='opencode_cli', model_name='ollama/x', capabilities={'charisma': 5})
    with pytest.raises(ValueError):
        ModelConfig(name='x', provider='opencode_cli', model_name='ollama/x', capabilities={'coding': 11})


def test_fable_and_mythos_are_one_premium_top_rung_above_opus():
    fable = {'id': 'fable', 'name': 'Fable', 'provider': 'claude_cli', 'model_name': 'fable'}
    mythos = {'id': 'mythos', 'name': 'Mythos', 'provider': 'claude_cli', 'model_name': 'claude-mythos-5-2'}
    drop = lambda p: {k: v for k, v in p.items() if k not in ('id', 'name')}  # noqa: E731
    assert drop(adaptive.profile(fable)) == drop(adaptive.profile(mythos))  # The same tier: nothing to choose between them.
    assert adaptive.profile(mythos)['cost_class'] == 'premium'
    _, chosen, ranked = pick('Design a zero-downtime migration strategy for this database.', FLEET + [fable, mythos])
    assert chosen['id'] == 'claude'  # Opus covers it at half the price.
    assert adaptive.stronger(ranked, {'claude'})['id'] in {'fable', 'mythos'}  # When Opus struggles, the top tier is next.


def test_the_repository_raises_the_stakes_before_any_agent_looks():
    calm = {'file_count': 40, 'languages': ['.py'], 'flagged': []}
    flagged = {'file_count': 40, 'languages': ['.py'], 'flagged': ['security', 'data']}
    easy, easy_pick, _ = pick('Fix the login timeout.', repo=calm)
    hard, hard_pick, _ = pick('Fix the login timeout.', repo=flagged)
    assert hard.risk == 'high' and easy.risk != 'high'
    assert hard.need('reasoning') >= easy.need('reasoning') and hard.need('architecture') > easy.need('architecture')


def test_stronger_stops_when_nothing_stronger_is_left():
    _, _, ranked = pick('Add pagination to the customer API.')
    nxt = adaptive.stronger(ranked, {'qwen'})
    assert nxt and nxt['id'] == 'codex'
    nxt = adaptive.stronger(ranked, {'qwen', 'codex'})
    assert nxt and nxt['id'] == 'claude'
    assert adaptive.stronger(ranked, {'qwen', 'codex', 'claude'}) is None  # The loop is finite.


def test_struggle_is_a_failure_or_a_stated_inability_with_nothing_done():
    assert adaptive.struggled('', 'The tool exited with code 1.', 'edit', [])
    assert adaptive.struggled('I was unable to find the handler for this route.', None, 'edit', [])
    # An ordinary mistake in a productive attempt is not a reason to switch.
    assert adaptive.struggled('I could not find a test for it, so I added one.', None, 'edit', [{'path': 'a.py'}]) is None
    assert adaptive.struggled('Done.', None, 'edit', []) is None


class FakeTypesafeResponse:
    def __init__(self, answers):
        self._answers = answers
    def raise_for_status(self):
        pass
    def json(self):
        return {'answers': self._answers}


class FakeTypesafeClient:
    """Stands in for httpx.AsyncClient so a test controls TypeSafe's answers directly,
    the same way ScriptedAgent stands in for a real agent tool."""
    def __init__(self, answers=None, sent=None, **_):
        self.answers = answers or {}
        self._sent = sent

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        if self._sent is not None:
            self._sent.append(json)
        return FakeTypesafeResponse(self.answers)


def choice(value, confidence=0.95):
    return {'type': 'choice', 'choice': value, 'confidence': confidence, 'probabilities': {value: confidence}}


def noul(value):
    return {'type': 'noul', 'noul': value}


@pytest.mark.asyncio
async def test_typesafe_requirements_reads_answers_through_the_same_derivation_as_heuristics(monkeypatch):
    sent = []
    answers = {'task_type': choice('planning', 0.9), 'broad_scope': noul(0.85), 'ambiguous': noul(0.9),
              'security_risk': noul(0.1), 'data_risk': noul(0.98), 'money_risk': noul(0.1), 'external_risk': noul(0.1)}
    monkeypatch.setattr(adaptive.httpx, 'AsyncClient', lambda **kw: FakeTypesafeClient(answers, sent))
    repo = {'file_count': 40, 'languages': ['.py'], 'flagged': []}
    result = await adaptive.typesafe_requirements('Design a zero-downtime migration strategy.', repo, 'sk-test', 'jev-latest')
    # planning is not in AMBIGUITY_APPLIES_TO, so a high `ambiguous` noul is ignored for it -
    # the same restriction the regex heuristic places on its own ambiguous signal.
    heuristic_planning = adaptive._derive('planning', True, False, ['data'], repo)
    assert result.requirements == heuristic_planning.requirements
    assert result.complexity == 'high' and result.risk == 'high'
    assert '90% task-classification confidence' in result.reason
    # The request actually sent to TypeSafe carries the request text and the repo signals, and
    # nothing else - no project file contents.
    assert sent[0]['state'] == {'request': 'Design a zero-downtime migration strategy.', 'repository': repo}
    assert set(sent[0]['questions']) == {'task_type', 'broad_scope', 'ambiguous', 'effort', 'security_risk', 'data_risk', 'money_risk', 'external_risk'}
    assert result.effort is None  # No effort answer leaves the tool at its own default.


@pytest.mark.asyncio
async def test_low_task_classification_confidence_routes_conservatively(monkeypatch):
    answers = {'task_type': choice('implementation', 0.33), 'broad_scope': noul(0.1), 'ambiguous': noul(0.1),
              'security_risk': noul(0.1), 'data_risk': noul(0.1), 'money_risk': noul(0.1), 'external_risk': noul(0.1)}
    monkeypatch.setattr(adaptive.httpx, 'AsyncClient', lambda **kw: FakeTypesafeClient(answers))
    repo = {'file_count': 40, 'languages': ['.py'], 'flagged': []}
    uncertain = await adaptive.typesafe_requirements('Build the requested feature.', repo, 'sk-test')
    normal = adaptive._derive('implementation', False, False, [], repo)
    cheap = {**QWEN, 'capabilities': normal.requirements}

    assert '33% task-classification confidence' in uncertain.reason
    assert uncertain.complexity == 'medium'
    assert all(uncertain.need(capability) >= 8 for capability in
               ('reasoning', 'planning', 'review', 'repository', 'instruction_following'))
    assert adaptive.choose(normal, [cheap, CODEX, CLAUDE])[0]['id'] == 'qwen'
    assert adaptive.choose(uncertain, [cheap, CODEX, CLAUDE])[0]['id'] == 'codex'


@pytest.mark.asyncio
async def test_ambiguous_noul_only_applies_to_tasks_with_a_determinate_target(monkeypatch):
    # "Fix authentication." - debugging IS in AMBIGUITY_APPLIES_TO, so a high ambiguous noul
    # should raise reasoning/repository the same way the regex heuristic's own ambiguous case does.
    answers = {'task_type': choice('debugging', 0.95), 'broad_scope': noul(0.1), 'ambiguous': noul(0.95),
              'security_risk': noul(0.9), 'data_risk': noul(0.1), 'money_risk': noul(0.1), 'external_risk': noul(0.1)}
    monkeypatch.setattr(adaptive.httpx, 'AsyncClient', lambda **kw: FakeTypesafeClient(answers))
    repo = {'file_count': 10, 'languages': [], 'flagged': []}
    result = await adaptive.typesafe_requirements('Fix authentication.', repo, 'sk-test')
    expected = adaptive._derive('debugging', False, True, ['security'], repo)
    assert result.requirements == expected.requirements
    assert 'ambiguous' in result.reason


@pytest.mark.asyncio
async def test_typesafe_requirements_returns_none_on_failure_rather_than_raising(monkeypatch):
    class BoomClient(FakeTypesafeClient):
        async def post(self, *a, **kw):
            raise RuntimeError('network is down')
    monkeypatch.setattr(adaptive.httpx, 'AsyncClient', lambda **kw: BoomClient())
    result = await adaptive.typesafe_requirements('Explain this.', {'file_count': 0, 'languages': [], 'flagged': []}, 'sk-test')
    assert result is None


@pytest.mark.asyncio
async def test_classify_dispatches_typesafe_models_and_falls_back_without_a_key(monkeypatch):
    # No stored key at all -> heuristics immediately, never calls out.
    unkeyed = {'id': 'ts', 'name': 'TypeSafe', 'provider': 'typesafe', 'model_name': 'jev-latest', 'encrypted_key': None}
    requirements, by = await adaptive.classify('Explain this.', {'file_count': 0, 'languages': [], 'flagged': []}, unkeyed, lambda v: v)
    assert by == 'heuristics (classifier unavailable)' and requirements.task_type == 'explain'

    # A working key dispatches to typesafe_requirements and is credited by the model's own name.
    keyed = {**unkeyed, 'encrypted_key': 'enc'}
    async def fake_typesafe(content, repo, api_key, model):
        assert api_key == 'sk-decrypted' and model == 'jev-latest'
        return adaptive._derive('explain', False, False, [], repo)
    monkeypatch.setattr(adaptive, 'typesafe_requirements', fake_typesafe)
    requirements, by = await adaptive.classify('Explain this.', {'file_count': 0, 'languages': [], 'flagged': []}, keyed, lambda v: 'sk-decrypted')
    assert by == 'TypeSafe' and requirements.task_type == 'explain'


@pytest.mark.asyncio
async def test_a_failed_classifier_falls_back_to_heuristics():
    bogus = {'id': 'x', 'name': 'Bogus', 'provider': 'custom_openai', 'model_name': 'x', 'base_url': 'http://127.0.0.1:9/v1', 'encrypted_key': None}
    requirements, by = await adaptive.classify('Explain what this function does.', {'file_count': 1, 'languages': [], 'flagged': []}, bogus, lambda v: v)
    assert requirements.task_type == 'explain' and 'heuristics' in by


def make(tmp_path, respond):
    store = setup_store(tmp_path/'state')
    for row in (QWEN, CODEX, CLAUDE):
        config = ModelConfig(name=row['name'], provider=row['provider'], model_name=row['model_name'])
        store.put('tenant-a', 'models', {'id': row['id'], **config.model_dump(exclude={'api_key'}), 'encrypted_key': None, 'key_hint': 'Subscription login', 'status': 'connected'})
    for row in ('claude_cli', 'codex_cli', 'opencode_cli'):
        store.delete('tenant-a', 'models', row)  # Only the three named agents take part.
    folder = tmp_path/'work'
    folder.mkdir()
    (folder/'app.py').write_text('print(1)\n', encoding='utf-8')
    agent = ScriptedAgent(respond=respond)
    runner = AgentRunner(store, agent)
    project, session = open_project(store, runner, 'tenant-a', folder)
    return store, runner, agent, project, session, folder


@pytest.mark.asyncio
async def test_an_adaptive_turn_chooses_an_agent_and_records_why(tmp_path):
    async def respond(config, prompt, mode, root):
        return AgentResult(f'answered by {config["name"]}', 10, 5)
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    session = await turn(runner, store, 'tenant-a', project, session, 'Explain what app.py does.', ADAPTIVE, 'read')
    reply = session['messages'][-1]
    assert reply['status'] == 'complete' and reply['model_id'] == 'qwen' and reply['content'] == 'answered by Qwen local'
    routing = reply['routing']
    assert routing['mode'] == 'adaptive' and routing['chosen']['id'] == 'qwen' and routing['escalations'] == 0
    assert routing['requirements']['task_type'] == 'explain' and 'cheapest' in routing['chosen']['because']
    assert routing['candidates'][0]['id'] == 'qwen'


@pytest.mark.asyncio
async def test_a_failing_agent_hands_the_same_turn_to_a_stronger_one_with_a_handoff(tmp_path):
    async def respond(config, prompt, mode, root):
        if config['id'] == 'qwen':
            (Path(root)/'partial.txt').write_text('half', encoding='utf-8')
            raise ProviderError('The OpenCode command line tool exited with code 1.')
        return AgentResult(f'finished by {config["name"]}', 10, 5)
    store, runner, agent, project, session, folder = make(tmp_path, respond)
    session = await turn(runner, store, 'tenant-a', project, session, 'Change the printed number to 2.', ADAPTIVE, 'edit')
    reply = session['messages'][-1]
    assert reply['status'] == 'complete' and reply['model_id'] == 'codex' and reply['content'] == 'finished by Codex'
    assert reply['routing']['escalations'] == 1
    assert [a['name'] for a in reply['routing']['attempts']] == ['Qwen local', 'Codex']
    assert 'exited with code 1' in reply['routing']['attempts'][0]['outcome']
    # The stronger agent was told what happened, and what is already on disk, rather than restarted cold.
    handed = agent.calls[-1]['prompt']
    assert 'HANDOFF FROM A PREVIOUS AGENT' in handed and 'Qwen local' in handed and 'partial.txt' in handed
    assert 'Change the printed number to 2.' in handed
    assert any(c['path'] == 'partial.txt' for c in reply['changes'])  # The turn's record spans both attempts.


@pytest.mark.asyncio
async def test_an_agent_that_says_it_cannot_and_changed_nothing_is_escalated(tmp_path):
    async def respond(config, prompt, mode, root):
        if config['id'] == 'qwen':
            return AgentResult('I am unable to complete this without more context.', 5, 5)
        return AgentResult('Implemented.', 10, 5)
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    session = await turn(runner, store, 'tenant-a', project, session, 'Update the greeting text.', ADAPTIVE, 'edit')
    reply = session['messages'][-1]
    assert reply['model_id'] == 'codex' and reply['routing']['escalations'] == 1
    assert 'could not complete' in reply['routing']['attempts'][0]['outcome']
    # Saying it cannot is friction, so the stronger agent re-planned before taking over.
    assert [(c['model_id'], c['mode']) for c in agent.calls] == [('qwen', 'edit'), ('codex', 'read'), ('qwen', 'edit'), ('codex', 'edit')]


def checked(store, project, folder, passed_before):
    """A project whose tests compile app.py, with Adaptive checking on and the last check's result recorded."""
    (folder/'pytest.ini').write_text('[pytest]\n', encoding='utf-8')
    (folder/'test_app.py').write_text("def test_app_compiles():\n    compile(open('app.py').read(), 'app.py', 'exec')\n", encoding='utf-8')
    store.put('tenant-a', 'projects', {**project, 'check_adaptive': True, 'checks_passed': passed_before})


@pytest.mark.asyncio
async def test_a_change_that_breaks_the_tests_is_replanned_by_a_stronger_agent_and_retried_cheaply(tmp_path):
    async def respond(config, prompt, mode, root):
        if config['id'] == 'codex':
            assert mode == 'read'  # The planner never edits.
            assert 'python -m pytest -q' in prompt and 'SyntaxError' in prompt
            return AgentResult('1. Close the parenthesis in app.py.', 5, 5)
        fixed = 'Close the parenthesis' in prompt
        (Path(root)/'app.py').write_text('print(2)\n' if fixed else 'print(2\n', encoding='utf-8')
        return AgentResult('Changed.', 5, 5)
    store, runner, agent, project, session, folder = make(tmp_path, respond)
    checked(store, project, folder, True)
    session = await turn(runner, store, 'tenant-a', project, session, 'Change the printed number to 2.', ADAPTIVE, 'edit')
    reply = session['messages'][-1]
    assert [(c['model_id'], c['mode']) for c in agent.calls] == [('qwen', 'edit'), ('codex', 'read'), ('qwen', 'edit')]
    assert reply['status'] == 'complete' and reply['model_id'] == 'qwen'
    routing = reply['routing']
    assert routing['escalations'] == 0 and routing['replans'] == 1 and routing['plans'][0]['by'] == 'Codex'
    assert [c['passed'] for c in routing['checks']] == [False, True]
    assert 'tests failed' in routing['attempts'][0]['outcome'] and routing['attempts'][1]['outcome'] == 'completed'
    assert (folder/'app.py').read_text(encoding='utf-8') == 'print(2)\n'
    assert store.get('tenant-a', 'projects', project['id'])['checks_passed'] is True


@pytest.mark.asyncio
async def test_a_cheap_agent_that_fails_again_after_the_plan_hands_the_turn_up(tmp_path):
    async def respond(config, prompt, mode, root):
        if config['id'] == 'qwen':
            (Path(root)/'app.py').write_text('print(2\n', encoding='utf-8')
            return AgentResult('Changed.', 5, 5)
        if mode == 'read':
            return AgentResult('1. Close the parenthesis.', 5, 5)
        (Path(root)/'app.py').write_text('print(2)\n', encoding='utf-8')
        return AgentResult('Fixed.', 5, 5)
    store, runner, agent, project, session, folder = make(tmp_path, respond)
    checked(store, project, folder, True)
    session = await turn(runner, store, 'tenant-a', project, session, 'Change the printed number to 2.', ADAPTIVE, 'edit')
    reply = session['messages'][-1]
    assert [(c['model_id'], c['mode']) for c in agent.calls] == [('qwen', 'edit'), ('codex', 'read'), ('qwen', 'edit'), ('codex', 'edit')]
    assert reply['model_id'] == 'codex' and reply['routing']['escalations'] == 1 and reply['routing']['replans'] == 1
    assert 'python -m pytest -q' in agent.calls[-1]['prompt']  # The agent taking over sees the failing output.


@pytest.mark.asyncio
async def test_a_suite_that_was_already_failing_is_not_blamed_on_the_agent(tmp_path):
    async def respond(config, prompt, mode, root):
        (Path(root)/'app.py').write_text('print(2\n', encoding='utf-8')
        return AgentResult('Changed.', 5, 5)
    store, runner, agent, project, session, folder = make(tmp_path, respond)
    checked(store, project, folder, False)
    session = await turn(runner, store, 'tenant-a', project, session, 'Change the printed number to 2.', ADAPTIVE, 'edit')
    reply = session['messages'][-1]
    assert [c['model_id'] for c in agent.calls] == ['qwen'] and reply['status'] == 'complete'
    assert reply['routing']['checks'] == [{'command': 'python -m pytest -q', 'passed': False}]


@pytest.mark.asyncio
async def test_escalation_is_capped_and_ends_in_a_reported_failure(tmp_path):
    async def respond(config, prompt, mode, root):
        raise ProviderError(f'{config["name"]} exited with code 1.')
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    session = await turn(runner, store, 'tenant-a', project, session, 'Update the greeting text.', ADAPTIVE, 'edit')
    reply = session['messages'][-1]
    assert reply['status'] == 'failed' and reply['routing']['escalations'] == 2
    assert [c['model_id'] for c in agent.calls] == ['qwen', 'codex', 'claude']  # Once each, then stop.
    assert not runner.busy('tenant-a', session['id'])


@pytest.mark.asyncio
async def test_a_manual_choice_is_never_second_guessed(tmp_path):
    # The answer of the agent you picked stands: a weak reply is not escalated, and an agent that
    # cannot run reports its own failure instead of silently changing the manually selected model.
    async def respond(config, prompt, mode, root):
        if config['id'] == 'qwen':
            return AgentResult("I can't do that.", 1, 1)
        raise ProviderError(f'{config["name"]} exited with code 1.')
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    session = await turn(runner, store, 'tenant-a', project, session, 'Explain app.py.', 'qwen', 'read')
    reply = session['messages'][-1]
    assert reply['status'] == 'complete' and reply['model_id'] == 'qwen' and reply['routing'] == {'mode': 'manual'}
    assert [c['model_id'] for c in agent.calls] == ['qwen']
    session = await turn(runner, store, 'tenant-a', project, session, 'Explain app.py.', 'codex', 'read')
    reply = session['messages'][-1]
    assert reply['status'] == 'failed' and reply['model_id'] == 'codex'
    assert [c['model_id'] for c in agent.calls] == ['qwen', 'codex']
    assert reply['routing'] == {'mode': 'manual'}


@pytest.mark.asyncio
async def test_adaptive_needs_an_agent_and_a_disabled_row_is_not_one(tmp_path):
    async def respond(config, prompt, mode, root):
        return AgentResult('ok', 1, 1)
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    for row in ('qwen', 'codex', 'claude'):
        model = store.get('tenant-a', 'models', row)
        model['enabled'] = False
        store.put('tenant-a', 'models', model)
    with pytest.raises(ValueError, match='at least one'):
        runner.send('tenant-a', project['id'], session['id'], 'hello', ADAPTIVE, 'read')


def test_requirements_are_validated_not_trusted():
    with pytest.raises(ValueError):
        TaskRequirements(task_type='wizardry', complexity='low', risk='low', requirements={})
    with pytest.raises(ValueError):
        TaskRequirements(task_type='explain', complexity='enormous', risk='low', requirements={})


def test_codex_families_have_their_own_default_profiles():
    from backend.adaptive import profile
    row = lambda name: {'id': name, 'name': name, 'provider': 'codex_cli', 'model_name': name}
    astra, sol, luna = profile(row('gpt-6-astra')), profile(row('gpt-6-sol')), profile(row('gpt-6-luna'))
    assert (astra['cost_class'], sol['cost_class'], luna['cost_class']) == ('high', 'medium', 'low')
    assert astra['reasoning'] > sol['reasoning'] > luna['reasoning'] and luna['speed'] > astra['speed']
    assert profile(row('gpt-5.6-sol')) == {**profile(row('gpt-5.5')), 'id': 'gpt-5.6-sol', 'name': 'gpt-5.6-sol'}  # Older rows are unchanged.
    # The row's own numbers still win over the family default.
    custom = profile({**row('gpt-6-luna'), 'capabilities': {'coding': 9}, 'cost_class': 'free'})
    assert custom['coding'] == 9 and custom['cost_class'] == 'free'


def test_a_track_record_moves_a_profile_and_resets_with_a_new_model(tmp_path):
    from backend.adaptive import TRACK_KIND, describe_track, profile, record_outcome, track_for
    from tests.harness import setup_store
    store = setup_store(tmp_path/'state')
    model = {'id': 'nemo', 'name': 'Nemotron', 'provider': 'opencode_cli', 'model_name': 'opencode/nemotron-3-ultra-free'}
    plain = profile(model)
    record_outcome(store, 'tenant-a', model, done=1)
    records = {r['id']: r for r in store.list('tenant-a', TRACK_KIND)}
    assert profile({**model, 'track': track_for(model, records)})['coding'] == plain['coding']  # One task says too little.
    record_outcome(store, 'tenant-a', model, done=2, fixes=2)
    record_outcome(store, 'tenant-a', model, failed=2, overflows=1)
    records = {r['id']: r for r in store.list('tenant-a', TRACK_KIND)}
    assert profile({**model, 'track': track_for(model, records)})['coding'] == plain['coding']  # Five tasks are still too few to move it.
    record_outcome(store, 'tenant-a', model, failed=8)
    records = {r['id']: r for r in store.list('tenant-a', TRACK_KIND)}
    track = track_for(model, records)
    assert describe_track(track) == 'track record: 1 of 13 tasks accepted first time, 10 failed, 1 ran out of context'
    assert profile({**model, 'track': track})['coding'] == plain['coding'] - 2
    assert profile({**model, 'track': track, 'capabilities': {'coding': 9}})['coding'] == 9  # The user's word still wins.
    assert track_for({**model, 'model_name': 'opencode/other'}, records) is None  # A new model starts clean.
    clean = {'done': 14, 'failed': 0, 'fixes': 0, 'model_name': model['model_name']}
    assert profile({**model, 'track': clean})['coding'] == plain['coding']  # A clean record never lifts it: that loop crowded out every stronger agent.

def test_a_track_record_is_judged_against_a_prior_and_fades_with_age():
    from datetime import datetime, timedelta, timezone
    from backend.adaptive import TRACK_MINIMUM, aged, track_shift
    now = datetime.now(timezone.utc)
    stamp = lambda days: (now - timedelta(days=days)).isoformat()
    # The minimum: a run of failures too short to be a pattern (the three sign-in errors that once cost DeepSeek two points).
    assert track_shift({'done': 0, 'failed': TRACK_MINIMUM - 1, 'fixes': 0, 'updated_at': stamp(0)}) == 0
    # The prior: 3 clean in 12 is a raw rate of 0.25, which alone would be -2; with the prior it is -1.
    assert track_shift({'done': 3, 'failed': 9, 'fixes': 0, 'updated_at': stamp(0)}) == -1
    assert track_shift({'done': 0, 'failed': 30, 'fixes': 0, 'updated_at': stamp(0)}) == -2
    # Aging: the same thirty failures, a month old, are forgotten without the agent running again.
    old = {'done': 0, 'failed': 30, 'fixes': 0, 'updated_at': stamp(28)}
    assert round(aged(old, now)['failed']) == 2 and track_shift(old) == 0
    assert aged({'done': 3}, now) == {'done': 3}  # A record with no timestamp is left as it is.


@pytest.mark.asyncio
async def test_jev_sets_how_hard_codex_thinks_on_the_agent_the_user_picked(tmp_path, monkeypatch):
    from backend.broker import agent_argv
    answers = {'task_type': choice('edit_simple'), 'broad_scope': noul(0.1), 'ambiguous': noul(0.1), 'effort': choice('low'),
               'security_risk': noul(0.1), 'data_risk': noul(0.1), 'money_risk': noul(0.1), 'external_risk': noul(0.1)}
    monkeypatch.setattr(adaptive.httpx, 'AsyncClient', lambda **kw: FakeTypesafeClient(answers))
    async def respond(config, prompt, mode, root):
        return AgentResult('done', 10, 5)
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    jev = ModelConfig(name='Jev', provider='typesafe', model_name='jev-latest')
    store.put('tenant-a', 'models', {'id': 'jev', **jev.model_dump(exclude={'api_key'}), 'encrypted_key': store.encrypt('sk-test'), 'key_hint': '', 'status': 'connected'})
    with store.db() as db:
        value = json.loads(db.execute("SELECT data FROM tenants WHERE id='tenant-a'").fetchone()[0])
        db.execute("UPDATE tenants SET data=? WHERE id='tenant-a'", (json.dumps({**value, 'router_model_id': 'jev'}),))
    session = await turn(runner, store, 'tenant-a', project, session, 'Rename the button label.', 'codex', 'edit')
    assert agent.calls[-1]['extras']['effort'] == 'low' and session['messages'][-1]['routing']['effort'] == 'low'
    session = await turn(runner, store, 'tenant-a', project, session, 'Rename it back.', 'claude', 'edit')
    assert agent.calls[-1]['extras']['effort'] is None  # Claude keeps its own effort: its prompt cache is keyed on it.
    argv = agent_argv('codex_cli', ['codex'], 'gpt-6-sol', 'edit', tmp_path, tmp_path/'f', {'effort': 'low'})
    assert argv[argv.index('model_reasoning_effort="low"') - 1] == '-c' and argv.index('model_reasoning_effort="low"') < argv.index('exec')


async def turn_at(runner, store, project, session, content, model_id, effort):
    runner.send('tenant-a', project['id'], session['id'], content, model_id, 'edit', effort=effort)
    await asyncio.gather(runner.turns[('tenant-a', session['id'])], return_exceptions=True)
    return store.get('tenant-a', 'sessions', session['id'])


@pytest.mark.asyncio
async def test_the_users_effort_beats_the_agents_default_and_jev(tmp_path, monkeypatch):
    asked = []
    class Counting(FakeTypesafeClient):
        async def post(self, *a, **kw):
            asked.append(1)
            return await super().post(*a, **kw)
    answers = {'task_type': choice('edit_simple'), 'broad_scope': noul(0.1), 'ambiguous': noul(0.1), 'effort': choice('low'),
               'security_risk': noul(0.1), 'data_risk': noul(0.1), 'money_risk': noul(0.1), 'external_risk': noul(0.1)}
    monkeypatch.setattr(adaptive.httpx, 'AsyncClient', lambda **kw: Counting(answers))
    async def respond(config, prompt, mode, root):
        return AgentResult('done', 10, 5)
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    jev = ModelConfig(name='Jev', provider='typesafe', model_name='jev-latest')
    store.put('tenant-a', 'models', {'id': 'jev', **jev.model_dump(exclude={'api_key'}), 'encrypted_key': store.encrypt('sk-test'), 'key_hint': '', 'status': 'connected'})
    with store.db() as db:
        value = json.loads(db.execute("SELECT data FROM tenants WHERE id='tenant-a'").fetchone()[0])
        db.execute("UPDATE tenants SET data=? WHERE id='tenant-a'", (json.dumps({**value, 'router_model_id': 'jev'}),))
    session = await turn_at(runner, store, project, session, 'Rename the button label.', 'codex', 'xhigh')
    assert agent.calls[-1]['extras']['effort'] == 'xhigh' and session['messages'][-1]['routing']['effort'] == 'xhigh'
    assert not asked  # The user chose, so Jev was never asked.
    claude = store.get('tenant-a', 'models', 'claude')
    store.put('tenant-a', 'models', {**claude, 'effort': 'high'})
    session = await turn_at(runner, store, project, session, 'Rename it back.', 'claude', None)
    assert agent.calls[-1]['extras']['effort'] == 'high'  # The agent's default.
    session = await turn_at(runner, store, project, session, 'And again.', 'claude', 'max')
    assert agent.calls[-1]['extras']['effort'] == 'max' and session['messages'][-1]['effort'] == 'max'
    session = await turn_at(runner, store, project, session, 'Once more.', 'codex', 'max')
    assert agent.calls[-1]['extras']['effort'] == 'low' and asked  # Codex takes no max: dropped, and Jev's read applies.


def test_each_tool_gets_effort_in_its_own_spelling(tmp_path):
    from backend.agent import turn_effort
    from backend.broker import agent_argv
    argv = agent_argv('claude_cli', ['claude'], 'opus', 'edit', tmp_path, tmp_path/'f', {'effort': 'xhigh'})
    assert argv[argv.index('--effort') + 1] == 'xhigh'
    assert '--effort' not in agent_argv('claude_cli', ['claude'], 'opus', 'edit', tmp_path, tmp_path/'f', {})
    argv = agent_argv('opencode_cli', ['opencode'], 'x/y', 'edit', tmp_path, tmp_path/'f', {'effort': 'max'})
    assert argv[argv.index('--variant') + 1] == 'max'
    assert turn_effort({'provider': 'gemini_cli', 'effort': 'high'}, 'high') is None  # Antigravity names it in the model.
    assert turn_effort({'provider': 'claude_cli'}, None, 'low') is None  # Jev never sets Claude's effort.
    with pytest.raises(ValueError, match='low, medium, high, xhigh'):
        ModelConfig(name='C', provider='codex_cli', model_name='gpt-6-sol', effort='max')
    with pytest.raises(ValueError, match='no effort setting'):
        ModelConfig(name='G', provider='gemini_cli', model_name='gemini-3.8-flash', effort='high')
    assert ModelConfig(name='C', provider='claude_cli', model_name='opus', effort='xhigh').effort == 'xhigh'


def test_a_benchmark_price_never_makes_an_agent_cheaper_and_low_effort_eases_the_need():
    from backend.adaptive import profile, choose, TaskRequirements, TASK_BASE
    row = lambda name: {'id': name, 'name': name, 'provider': 'codex_cli', 'model_name': name}
    cheap_run = {'deepswe': {'pass': 0.74, 'cost': 4.4}}  # Astra's API price at xhigh reads as "medium".
    assert profile({**row('gpt-6-astra'), 'benchmark': cheap_run})['cost_class'] == 'high'
    assert profile({**row('gpt-6-sol'), 'benchmark': {'deepswe': {'pass': 0.6, 'cost': 9.0}}})['cost_class'] == 'high'
    review = dict(TASK_BASE['review'], reasoning=10, architecture=10)
    agents = [row('gpt-6-astra'), row('gpt-6-sol')]
    hard = TaskRequirements(task_type='review', complexity='medium', risk='high', requirements=review, effort='high')
    assert choose(hard, agents)[0]['id'] == 'gpt-6-astra'  # Sol falls short, so the dearer agent is the only one sufficient.
    assert choose(hard.model_copy(update={'effort': 'low'}), agents)[0]['id'] == 'gpt-6-sol'


def test_an_agent_the_message_names_takes_the_turn():
    fable = {'id': 'fable', 'name': 'Claude Fable', 'provider': 'claude_cli', 'model_name': 'claude-fable-5-1'}
    ranked = adaptive.score(adaptive.heuristic_requirements('fix it', {'file_count': 40, 'languages': ['.py'], 'flagged': []}), [QWEN, CODEX, fable])
    assert adaptive.asked_for('Fable should do this: please review the plan', ranked)['id'] == 'fable'
    assert adaptive.asked_for('use sol for this', ranked)['id'] == 'codex'
    for text in ('Get Fable on it', 'give this to Fable', 'hand it over to Fable', 'Fable, take a look at the plan',
                 'Fable: review the PR', 'have Fable handle the migration', 'Fable can you check this', '@fable fix it',
                 'This one is for Fable to review', 'bring in Fable', 'Fable takes this one'):
        assert adaptive.asked_for(text, ranked)['id'] == 'fable', text
    for text in ('review the fable about the sol', "don't use Fable for this", 'a fable, then a story'):
        assert adaptive.asked_for(text, ranked) is None, text
    header = 'JC (Fable, Opus fallback): the plan for run 41575163575 is ready.'
    assert adaptive.asked_for(header, ranked)['id'] == 'fable'
    opus = {'id': 'opus', 'name': 'Claude Opus', 'provider': 'claude_cli', 'model_name': 'claude-opus-5-5'}
    assert adaptive.asked_for(header, [opus, *[r for r in ranked if r['id'] != 'fable']])['id'] == 'opus'  # Fable is down.
    assert adaptive.asked_for('JC (dev): the plan is ready', ranked) is None


@pytest.mark.asyncio
async def test_a_named_agent_holds_only_its_own_turn_and_the_next_one_is_routed_again(tmp_path):
    async def respond(config, prompt, mode, root):
        return AgentResult(f'answered by {config["name"]}', 10, 5)
    store, runner, agent, project, session, _ = make(tmp_path, respond)
    session = await turn(runner, store, 'tenant-a', project, session, 'Use Claude to explain what app.py does.', ADAPTIVE, 'read')
    assert session['messages'][-1]['model_id'] == 'claude'
    session = await turn(runner, store, 'tenant-a', project, session, 'Explain what app.py does.', ADAPTIVE, 'read')
    reply = session['messages'][-1]
    assert reply['routing']['mode'] == 'adaptive' and reply['model_id'] == 'qwen'


def test_the_agent_that_answered_last_keeps_the_conversation_only_when_that_costs_nothing():
    need = adaptive._derive('implementation', False, False, [], {'file_count': 40, 'languages': ['.py'], 'flagged': []})
    def local(id, short=0):
        return {**QWEN, 'id': id, 'capabilities': {c: v - short for c, v in need.requirements.items()}}
    best, close, short2, short3 = local('best'), local('close', 1), local('short2', 2), local('short3', 3)
    best['capabilities'] = {c: 10 for c in need.requirements}
    fleet = [best, close, short2, short3, CLAUDE]
    assert adaptive.choose(need, fleet)[0]['id'] == 'best'
    # An equal-cost agent that still covers the turn, or falls one point past tolerance, keeps it.
    assert adaptive.choose(need, fleet, previous_id='close')[0]['id'] == 'close'
    stayed = adaptive.choose(need, fleet, previous_id='short2')[0]
    assert stayed['id'] == 'short2' and 'keeps its own session' in stayed['because']
    # Too far short, high-risk work, a dearer agent, or one in cooldown hands over as before.
    assert adaptive.choose(need, fleet, previous_id='short3')[0]['id'] == 'best'
    assert adaptive.choose(need.model_copy(update={'risk': 'high'}), fleet, previous_id='short2')[0]['id'] == 'best'
    assert adaptive.choose(need, fleet, previous_id='claude')[0]['id'] == 'best'
    assert adaptive.choose(need, fleet, lambda model_id: model_id == 'close', previous_id='close')[0]['id'] == 'best'
