"""OpenCode 2 changed its command line: Frontier speaks both, and takes the newer of two installs."""
import json
from pathlib import Path

from backend import broker, localhealth, maintenance
from backend.broker import agent_argv


def test_opencode_1_keeps_its_command_line(tmp_path):
    argv = agent_argv('opencode_cli', ['opencode'], 'opencode/x-free', 'auto', tmp_path, tmp_path/'f',
                      {'effort': 'high', 'resume': 'ses_1', 'slash': {'name': 'review', 'args': 'src'}})
    assert '--standalone' not in argv and argv[argv.index('--log-level') + 1] == 'ERROR'
    assert argv[argv.index('--model') + 1] == 'opencode/x-free' and argv[argv.index('--variant') + 1] == 'high'
    assert argv[argv.index('--command') + 1:argv.index('--command') + 3] == ['review', 'src'] and argv[-1] == '--auto'


def test_opencode_2_runs_standalone_with_effort_on_the_model_and_the_command_as_the_message(tmp_path):
    extras = {'opencode_major': 2, 'effort': 'high', 'resume': 'ses_1', 'slash': {'name': 'review', 'args': 'src/auth.ts'}}
    argv = agent_argv('opencode_cli', ['opencode'], 'opencode/x-free', 'auto', tmp_path, tmp_path/'f', extras)
    # A private server: the shared background one would never see this turn's MCP servers, account or sandbox.
    assert argv[:3] == ['opencode', 'run', '--standalone']
    assert argv[argv.index('--log-level') + 1] == 'error'  # OpenCode 2 refuses ERROR.
    assert argv[argv.index('--model') + 1] == 'opencode/x-free#high'
    assert '--variant' not in argv and '--command' not in argv
    assert argv[argv.index('--session') + 1] == 'ses_1' and '--auto' in argv
    assert argv[-1] == '/review src/auth.ts'
    plain = agent_argv('opencode_cli', ['opencode'], 'opencode/x-free', 'read', tmp_path, tmp_path/'f', {'opencode_major': 2})
    assert plain[plain.index('--model') + 1] == 'opencode/x-free' and plain[plain.index('--agent') + 1] == 'plan'
    assert '--auto' not in plain and not plain[-1].startswith('/')


def test_the_newer_of_two_opencode_installs_takes_the_turns(tmp_path, monkeypatch):
    npm = tmp_path/'npm'/'opencode.cmd'
    native = tmp_path/'home'/'.opencode'/'bin'/'opencode.exe'
    for path in (npm, native):
        path.parent.mkdir(parents=True)
        path.write_text('', encoding='utf-8')
    monkeypatch.setattr(broker.Path, 'home', classmethod(lambda cls: tmp_path/'home'))
    monkeypatch.setattr(broker.shutil, 'which', lambda name: str(npm))
    versions = {str(npm): (1, 19, 6), str(native): (2, 4, 4)}
    monkeypatch.setattr(broker, 'tool_version', lambda launch: versions[str(launch)])
    assert broker.locate('opencode_cli') == str(native)
    versions[str(native)] = (1, 2, 0)  # An old native 1.x stays behind a newer one on the PATH.
    assert broker.locate('opencode_cli') == str(npm)


def test_opencode_major_reads_the_version_and_assumes_1_when_it_cannot(monkeypatch):
    monkeypatch.setattr(broker, 'tool_version', lambda launch: (2, 4, 4))
    assert broker.opencode_major(['opencode.exe']) == 2
    monkeypatch.setattr(broker, 'tool_version', lambda launch: (0,))
    assert broker.opencode_major(['opencode.exe']) == 1


def test_opencode_2_config_is_read_too(tmp_path, monkeypatch):
    config = tmp_path/'opencode.jsonc'
    config.write_text('{\n  // OpenCode 2 shape\n  "providers": {"lm": {"settings": {"baseURL": "http://127.0.0.1:1234/v1"},'
                      ' "models": {"qwen": {"limit": {"context": 32768}}}}},\n'
                      '  "model": {"providerID": "lm", "model": "qwen"},\n}', encoding='utf-8')
    monkeypatch.setenv('OPENCODE_CONFIG', str(config))
    assert localhealth.local_providers() == {'lm': 'http://127.0.0.1:1234/v1'}
    assert localhealth.context_limit({'provider': 'opencode_cli', 'model_name': 'lm/qwen'}) == 32768
    home = tmp_path/'home'
    (home/'.config'/'opencode').mkdir(parents=True)
    (home/'.config'/'opencode'/'opencode.jsonc').write_text(config.read_text(encoding='utf-8'), encoding='utf-8')
    monkeypatch.setattr(maintenance.Path, 'home', classmethod(lambda cls: home))
    assert maintenance.opencode_default() == 'lm/qwen'
    (home/'.config'/'opencode'/'opencode.jsonc').write_text(json.dumps({'model': 'a/b'}), encoding='utf-8')
    assert maintenance.opencode_default() == 'a/b'  # OpenCode 1's string still works.


def test_only_an_opencode_frontier_can_update_counts_as_updatable(monkeypatch, tmp_path):
    monkeypatch.setattr(maintenance.Path, 'home', classmethod(lambda cls: tmp_path))
    native = str(tmp_path/'.opencode'/'bin'/'opencode.exe')
    assert maintenance.updatable('opencode_cli', [native])  # `opencode upgrade`
    assert maintenance.updatable('opencode_cli', [str(Path('C:/npm/node_modules/@opencode/cli/bin/opencode.exe'))])
    # The old opencode-ai package stopped at 1.x; npm cannot lay @opencode/cli over it.
    assert not maintenance.updatable('opencode_cli', ['node', str(Path('C:/npm/node_modules/opencode-ai/bin/opencode'))])
    assert maintenance.updatable('codex_cli', ['node', str(Path('C:/npm/node_modules/@openai/codex/bin/codex.js'))])
