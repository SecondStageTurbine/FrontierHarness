"""Only this module launches an agent. No global credentials, no implicit environment routing.

A turn runs a locally installed agent command line tool, signed in with the user's own Claude,
ChatGPT or OpenCode subscription, so those credentials live outside this application and are
never seen by it. What the agent may do to the project is chosen per turn and translated here
into each tool's own spelling of the same three postures; nothing is silently escalated.

Several subscriptions can be connected to one provider. Each carries an account name whose
credential directory this module points the tool at, and a turn moves to the next connected
account when the selected one answers that its usage window is spent.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from .localprocess import child_env, child_flags, terminate
from .schemas import valid_effort
from .store import Store

# The package entry point keeps a shim-only npm install usable: create_subprocess_exec cannot
# execute a .cmd, and generated text must never be routed through cmd.exe.
CLI_TOOLS = {
    'claude_cli': ('claude', 'node_modules/@anthropic-ai/claude-code/cli.js', 'Claude Code'),
    'codex_cli': ('codex', 'node_modules/@openai/codex/bin/codex.js', 'Codex'),
    # OpenCode ships a compiled binary rather than a script, so this entry carries no extension.
    'opencode_cli': ('opencode', 'node_modules/opencode-ai/bin/opencode', 'OpenCode'),
    # Google's Gemini agent is now the Antigravity CLI, a native `agy` binary; the old npm `gemini` no longer signs in.
    'gemini_cli': ('agy', 'agy', 'Antigravity CLI'),
    'deepseek_harness': ('dsh', 'node_modules/@deepseek-ai/dsh/cli.js', 'DeepSeek Harness'),
}
# Each agent tool reads the subscription it is signed in as out of one directory. Pointing that
# variable at a directory per named account is the whole mechanism behind connecting more than
# one subscription to the same provider: nothing is copied, and no credential is read here.
ACCOUNT_HOME_VARS = {'claude_cli': ('CLAUDE_CONFIG_DIR',), 'codex_cli': ('CODEX_HOME',), 'opencode_cli': ('XDG_DATA_HOME',),
                     # agy has no variable of its own for its state; it keeps it under the home folder, so a named login gets its own home.
                     'gemini_cli': ('USERPROFILE', 'HOME')}
SIGNIN_COMMANDS = {'claude_cli': 'claude', 'codex_cli': 'codex login', 'opencode_cli': 'opencode auth login', 'gemini_cli': 'agy'}
# A spent subscription is skipped for this long before it is tried again. ponytail: a fixed
# window, because the three CLIs do not report a reset time in any shared form. Parse the real
# reset if idling an hour ever costs more than the two seconds a premature retry costs.
COOLDOWN_SECONDS = 3600
# An agentic turn reads, edits and runs checks, so it is bounded in minutes rather than seconds.
TURN_TIMEOUT = 28800
# The only CLI output this module reads rather than discards. A subscription with nothing left
# is a routine condition, not a broken install, and telling the two apart is what lets a turn
# move to the next login instead of stopping. Matched text is classified and then dropped.
LIMIT_PHRASES = ('usage limit', 'rate limit', 'rate_limit', 'limit reached', 'quota', 'too many requests', 'out of credit', 'insufficient_quota')

def cooling(broker, tenant_id, model_id):
    """Whether a login ran out of usage recently and is being given a rest, or its subscription already
    reports a spent window, so routing moves on before a turn is lost finding out."""
    return broker.cooldowns.get((tenant_id, model_id), 0) > time.monotonic() or window_spent(broker, tenant_id, model_id)


def subscription_of(model):
    """What a model's usage is counted against: its tool, its login and its model, except that OpenCode's models on
    one upstream provider (github-copilot, amazon-bedrock) all draw on that provider's one quota."""
    name = model.get('model_name') or ''
    pool = name.split('/')[0] if model.get('provider') == 'opencode_cli' and '/' in name else name
    return (model.get('provider'), model.get('account'), pool)


def window_spent(broker, tenant_id, model_id):
    """A usage window at 100% that has not reset yet, from the limits Frontier last read for the Usage view.
    Only what is cached is consulted: routing never waits on, or adds to, calls to the providers' endpoints."""
    from datetime import datetime, timezone

    from .maintenance import LIMITS_CACHE
    try:
        model = broker.store.get(tenant_id, 'models', model_id)
    except Exception:
        return False
    account = model.get('account')
    home = str(Path(broker.store.directory)/'subscriptions'/tenant_id/model['provider']/account) if account else str(None)
    result = LIMITS_CACHE.get((model.get('provider'), home), (0, None))[1]
    now_at = datetime.now(timezone.utc)
    for limit in (result or {}).get('limits') or []:
        try:
            resets = datetime.fromisoformat(limit['resets_at']) if limit.get('resets_at') else None
        except (TypeError, ValueError):
            resets = None
        if limit.get('percent', 0) >= 100 and (resets is None or resets > now_at):
            return True
    return False

class ProviderError(RuntimeError):
    def __init__(self, message, retryable=False, exhausted=False, worked=False, model_unavailable=False):
        super().__init__(message)
        self.retryable = retryable
        self.exhausted = exhausted  # A subscription with nothing left, which another login can serve.
        # The agent ran and did work before it stopped (it ran out of time). Any other failure means it could not
        # take the turn at all, which another agent can.
        self.worked = worked
        self.model_unavailable = model_unavailable

@dataclass
class AgentResult:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    served_by: str | None = None  # The model row that answered, when a spent subscription was switched away from.
    session_id: str | None = None  # The tool's own conversation id, for resuming it natively next turn.
    resumed: bool = False  # This turn continued the tool's own session rather than replaying the transcript.
    blocked: list = field(default_factory=list)  # Hosts the sandbox's network filter refused during the turn.
    totals: tuple | None = None  # Codex's running token totals for its whole session, which is what it reports.
    cached_tokens: int | None = None  # The part of input_tokens the tool read back from its prompt cache.

def is_exhausted(*texts):
    return any(phrase in (text or '').lower() for text in texts for phrase in LIMIT_PHRASES)

def strip_echo(text, prompt):
    """Output with the prompt, and any line of it, taken out."""
    if not text or not prompt:
        return text
    lines = {line.strip() for line in prompt.splitlines() if line.strip()}
    return '\n'.join(line for line in text.replace(prompt, '').splitlines() if line.strip() not in lines)

def cli_exit_error(provider, code, out, err, reported=''):
    """Why a tool stopped, when it left nothing readable behind. Output can echo the prompt, so
    it is classified here and the message says only what the user can act on. `reported` is the
    tool's own error message, when it gives one separately from the conversation (OpenCode does)."""
    if provider == 'codex_cli' and 'model is not supported when using codex with a chatgpt account' in reported.lower():
        return ProviderError(
            f'Codex rejected the model for this ChatGPT sign-in. {reported[:400].rstrip(".")}. '
            'Run /model in Codex with the same sign-in, then update the model identifier in Settings → Agents & providers.',
            model_unavailable=True,
        )
    if is_exhausted(out, err) or is_exhausted(reported, ''):
        return exhausted_error(provider)
    if reported:
        hint = (" The conversation outgrew the model's context window: give this model smaller tasks, or raise the context size"
                " of the model server and the limit in the tool's settings.") if 'context' in reported.lower() else ''
        return ProviderError(f'{CLI_TOOLS[provider][2]} stopped with an error: {reported[:400]}.{hint}')
    config_error = re.search(r'Error loading config\.toml:.*', ' '.join((err or '').split()))
    if config_error:
        return ProviderError(f'{CLI_TOOLS[provider][2]} could not start: {config_error.group(0)[:300]}')
    if provider == 'deepseek_harness':
        return ProviderError(f'DeepSeek Harness headless exited with code {code}. Check its headless profile and credentials in DeepSeek Harness.')
    return ProviderError(f'The {CLI_TOOLS[provider][2]} command line tool exited with code {code}. Run it once in a terminal to confirm the subscription is signed in.')

def exhausted_error(provider):
    if provider == 'deepseek_harness':
        return ProviderError('The model configured in DeepSeek Harness has no usage left. Check its provider billing or choose another agent.', retryable=True, exhausted=True)
    return ProviderError(f'The {CLI_TOOLS[provider][2]} subscription has no usage left in its current window.', retryable=True, exhausted=True)

def account_home(store, tenant_id, provider, account):
    """The directory holding one named subscription login, created on first use.

    Scoped by workspace for the reason every other entity is: one workspace's connected
    subscription must never serve another's turn. Frontier writes nothing into it; the tool does.
    """
    home = Path(store.directory)/'subscriptions'/tenant_id/provider/account
    home.mkdir(parents=True, exist_ok=True)
    # Claude Code refuses to start against a directory with no configuration file at all, and
    # exits before it can report the sign-in that is actually missing. An empty object is enough.
    config = home/'.claude.json'
    if provider == 'claude_cli' and not config.exists():
        config.write_text('{}', encoding='utf-8')
    return home

def account_env(store, tenant_id, config):
    """Point a tool at one named login. Empty means the machine's own default sign-in."""
    account = config.get('account')
    if not account or config['provider'] not in ACCOUNT_HOME_VARS:
        return {}
    home = str(account_home(store, tenant_id, config['provider'], account))
    return {variable: home for variable in ACCOUNT_HOME_VARS[config['provider']]}

# Where each tool's own installer puts it when that folder may not be on the PATH Frontier started with.
KNOWN_DIRS = {
    'claude_cli': ['~/.local/bin', '~/.claude/local', '%LOCALAPPDATA%/Programs/claude', '%LOCALAPPDATA%/Microsoft/WinGet/Links'],
    'codex_cli': ['~/.local/bin', '%LOCALAPPDATA%/Programs/codex', '%LOCALAPPDATA%/Microsoft/WinGet/Links'],
    'opencode_cli': ['~/.local/bin', '~/.opencode/bin', '%LOCALAPPDATA%/Microsoft/WinGet/Links'],
    'gemini_cli': ['%LOCALAPPDATA%/agy/bin', '~/.local/bin', '%LOCALAPPDATA%/Microsoft/WinGet/Links'],
    'deepseek_harness': ['~/.local/bin', '%LOCALAPPDATA%/Microsoft/WinGet/Links'],
}


def refresh_path():
    """Re-read PATH from the registry, as a new terminal would.

    Frontier lives in the tray, so it can outlive the moment a tool was installed; the PATH it
    inherited at login then lacks the folder the installer just added. Merging the current user and
    machine values in lets a tool installed a minute ago be found without restarting Frontier.
    """
    if os.name != 'nt':
        return
    import winreg
    parts = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'), (winreg.HKEY_CURRENT_USER, 'Environment')):
        try:
            with winreg.OpenKey(hive, key) as handle:
                value, _ = winreg.QueryValueEx(handle, 'Path')
                parts += [os.path.expandvars(v) for v in str(value).split(';') if v.strip()]
        except OSError:
            continue
    current = os.environ.get('PATH', '').split(';')
    merged = list(dict.fromkeys([p for p in current + parts if p]))
    os.environ['PATH'] = ';'.join(merged)


_versions: dict = {}


def tool_version(launch):
    """(major, minor, patch) a tool reports with --version, cached by its launch command and the program's modification
    time; (0,) when it will not say. `launch` is a path or a whole launch command (node and a script, say)."""
    argv = [str(launch)] if isinstance(launch, (str, Path)) else [str(part) for part in launch]
    try:
        key = (tuple(argv), os.stat(argv[-1]).st_mtime)
    except (OSError, IndexError):
        return (0,)
    if key not in _versions:
        try:
            out = subprocess.run([*argv, '--version'], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                                 env=child_env(NO_COLOR='1'), **child_flags()).stdout
            found = re.search(r'(\d+)\.(\d+)\.(\d+)', out or '')
            _versions[key] = tuple(int(n) for n in found.groups()) if found else (0,)
        except (OSError, subprocess.SubprocessError):
            _versions[key] = (0,)
    return _versions[key]


def opencode_major(launch):
    """OpenCode's major version for this launch command. 2 changed its command line (see agent_argv); 1 is assumed
    when the tool will not say, since that is the command line Frontier has always used."""
    return tool_version(launch)[0] or 1


def locate(provider):
    """The tool on PATH, else in the folders its installers use; None when it is nowhere."""
    name = CLI_TOOLS[provider][0]
    found = shutil.which(name)
    if found and provider == 'opencode_cli':
        # OpenCode 2 installs natively to ~/.opencode/bin while an npm 1.x may still be first on the PATH (the npm
        # package opencode-ai stopped at 1.x). Two installs: the newer one takes the turns.
        native = next((c for c in (Path.home()/'.opencode'/'bin'/(name+'.exe'), Path.home()/'.opencode'/'bin'/name) if c.is_file()), None)
        if native and Path(native).resolve() != Path(found).resolve() and tool_version(native) > tool_version(found):
            return str(native)
    if found:
        return found
    refresh_path()
    found = shutil.which(name)
    if found:
        return found
    for folder in KNOWN_DIRS.get(provider, []):
        base = Path(os.path.expandvars(os.path.expanduser(folder)))
        for candidate in (base/(name+'.exe'), base/(name+'.cmd'), base/name):
            if candidate.is_file():
                return str(candidate)
    return None


def package_bin(root, entry, name):
    """The program an npm package names for `name` in its package.json, resolved inside the package.

    `entry` is the legacy path of the tool's script under `root`; its first three segments locate the
    package folder (node_modules/<scope>/<pkg>, or two for an unscoped package).
    """
    parts = Path(entry).parts
    depth = 3 if len(parts) > 2 and parts[1].startswith('@') else 2
    package = Path(root, *parts[:depth])
    manifest = package/'package.json'
    if not manifest.is_file():
        return None
    try:
        bins = json.loads(manifest.read_text(encoding='utf-8')).get('bin')
    except (OSError, ValueError):
        return None
    target = bins if isinstance(bins, str) else (bins or {}).get(name) if isinstance(bins, dict) else None
    if not target:
        return None
    program = (package/target).resolve()
    for candidate in (program, program.with_suffix('.exe')) if os.name == 'nt' and not program.suffix else (program,):
        if candidate.is_file():
            return [str(candidate)]
    return None


def _need_node(label):
    raise ProviderError(f'{label} is installed through npm, so Node.js is required to run it, and node was not found on the path.')


def resolve_cli(provider):
    name, entry, label = CLI_TOOLS[provider]
    found = locate(provider)
    if found:
        suffix = Path(found).suffix.lower()
        # Windows cannot start a script shim directly, and an extensionless file there is one.
        shim = suffix in ('.cmd', '.bat', '.ps1') or (os.name == 'nt' and not suffix)
        if not shim:
            return [found]
    node = shutil.which('node')
    roots = ([Path(found).parent] if found else []) + ([Path(os.environ['APPDATA'])/'npm'] if os.environ.get('APPDATA') else [])
    for root in dict.fromkeys(roots):
        # What the installed package itself declares as its program comes first: newer Claude Code
        # releases ship a native bin/claude.exe in the npm package instead of the old cli.js.
        declared = package_bin(root, entry, name)
        if declared:
            return declared if declared[-1].lower().endswith('.exe') or not declared[-1].lower().endswith(('.js', '.mjs', '.cjs')) else ([node, declared[-1]] if node else _need_node(label))
        for script in ([root/entry] if entry.endswith('.js') else [root/(entry+'.exe'), root/entry]):
            if not script.is_file():
                continue
            if not entry.endswith('.js'):
                return [str(script)]  # A packaged binary starts itself; Node is not involved.
            if node:
                return [node, str(script)]
            raise ProviderError(f'{label} is installed through npm, so Node.js is required to run it, and node was not found on the path.')
    if provider == 'deepseek_harness' and os.name == 'nt' and os.environ.get('LOCALAPPDATA'):
        base = Path(os.environ['LOCALAPPDATA'])/'Programs'/'DeepSeek Harness'
        exe = base/'DeepSeek Harness.exe'
        script = base/'resources'/'app.asar'/'dsh'/'node_modules'/'@deepseek-ai'/'dsh-desktop-host'/'lib'/'cli.js'
        if exe.is_file() and (base/'resources'/'app.asar').is_file():
            return [str(exe), '--expose-internals', str(script)]
    hint = {'claude_cli': 'Install it from https://claude.com/claude-code (in PowerShell: irm https://claude.ai/install.ps1 | iex), run `claude` once in a terminal to sign in',
            'codex_cli': 'Install it with `npm install -g @openai/codex`, run `codex login` once',
            'opencode_cli': 'Install it with `npm install -g @opencode/cli` (or OpenCode\'s own installer from https://opencode.ai), run `opencode auth login` once',
            'gemini_cli': 'Install it from https://antigravity.google, run `agy` once in a terminal to sign in'}.get(provider, 'Install it and sign in once in a terminal')
    raise ProviderError(f'The {label} command line tool was not found on this computer: `{name}` is not on the PATH and not in the folders its installer uses. {hint}, then press Test connection again.')


def toml_value(value):
    """A Python value as the TOML literal Codex's `-c key=value` override reads."""
    if isinstance(value, dict):
        return '{' + ', '.join(f'{k} = {toml_value(v)}' for k, v in value.items()) + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(toml_value(v) for v in value) + ']'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return json.dumps(str(value))

def mcp_config_for_claude(servers, approval=None):
    entries = {}
    for server in servers:
        entries[server['name']] = ({'type': 'http', 'url': server['url']} if server.get('transport') == 'http'
                                   else {'command': server['command'], 'args': server.get('args') or [], 'env': server.get('env') or {}})
    if approval:
        entries['frontier'] = {'command': approval['command'][0], 'args': approval['command'][1:],
                               'env': {'FRONTIER_URL': approval['url'], 'FRONTIER_TOKEN': approval['token'], **approval.get('env', {})}}
    return {'mcpServers': entries}

def mcp_config_for_opencode(servers):
    entries = {}
    for server in servers:
        entries[server['name']] = ({'type': 'remote', 'url': server['url'], 'enabled': True} if server.get('transport') == 'http'
                                   else {'type': 'local', 'command': [server['command'], *(server.get('args') or [])], 'environment': server.get('env') or {}, 'enabled': True})
    return {'mcp': entries}

def codex_write_mode(extras):
    """Codex's own Windows sandbox cannot start at low integrity; under Frontier's file sandbox, which confines
    writes to the project just as workspace-write does, Codex runs without its own."""
    return 'danger-full-access' if (extras or {}).get('outer_sandbox') else 'workspace-write'

# What a team worker may never do, under any posture, Full auto included. A worker runs unattended and its
# changes are folded back into the lead's folder, so nothing it does needs to leave the machine or outlive the
# task; these would, and one prompt injection in a worker's turn would otherwise run them unasked.
# ponytail: Claude only (its deny rules also catch these inside `a && b`); Codex and OpenCode have no deny list.
WORKER_FLOOR = ['Bash(git push:*)', 'Bash(gh pr create:*)', 'Bash(gh pr merge:*)', 'Bash(gh release:*)', 'Bash(gh repo delete:*)',
                'Bash(npm publish:*)', 'Bash(cargo publish:*)', 'Bash(twine upload:*)', 'mcp__frontier__slack_reply', 'mcp__frontier__message_session']
FRONTIER_TOOLS = ('ask_user', 'board_list', 'board_add', 'board_update', 'slack_reply', 'list_sessions', 'read_session', 'message_session')  # Served by permission_tool beside `approve`.
CODEX_BROWSER_PLUGINS = ('browser@openai-bundled', 'chrome@openai-bundled', 'computer-use@openai-bundled', 'unified-computer-use@openai-bundled')

def remember_commands(store, tenant_id, out):
    """The slash commands Claude Code reports when a turn starts (its built-ins, plugins and skills), kept for the composer's menu."""
    for line in out.splitlines()[:40]:
        if '"subtype":"init"' in line.replace(' ', ''):
            try:
                names = json.loads(line).get('slash_commands') or []
            except ValueError:
                return
            if names:
                store.put(tenant_id, 'agent_commands', {'id': 'claude_cli', 'commands': sorted(set(names))})
            return


def windows_shim(command, args):
    """Codex starts an MCP server without a shell, so on Windows a bare `npx` (really npx.cmd) never
    launches and the server's tools silently go missing; a .cmd or .bat runs through cmd instead."""
    found = shutil.which(command) if os.name == 'nt' else None
    if found and found.lower().endswith(('.cmd', '.bat')):
        return 'cmd', ['/c', command, *args]
    return command, args


def codex_own_servers(home):
    """The MCP server names the user's Codex config.toml already defines; none when no home is given."""
    import tomllib
    if not home:
        return set()
    try:
        config = tomllib.loads((Path(home)/'config.toml').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return set()
    return set(config.get('mcp_servers') or {})

def agent_argv(provider, launch, model_name, mode, root, final_path, extras=None):
    """One posture, four spellings. This is the only place the tools differ on power.

    `extras` carries what a turn adds beyond the posture: the workspace's MCP servers, and for
    Claude under Edit files, the approval tool that turns a permission prompt into a card.
    """
    extras = extras or {}
    servers = extras.get('mcp_servers') or []
    if provider == 'deepseek_harness':
        if mode != 'auto':
            raise ProviderError('DeepSeek Harness headless supports Full auto only; choose Full auto or another agent.')
        if model_name != 'headless':
            raise ProviderError('DeepSeek Harness uses the model configured in its headless profile; use "headless" as the model identifier.')
        return [*launch, 'headless', '--json', *(['--session-id', extras['resume']] if extras.get('resume') else []), '-']
    if provider == 'claude_cli':
        # Not `plan` mode for Read only: that makes Claude act as a planner — it writes a plan
        # file into its own home and answers about that file — which is a side effect outside
        # the project and the wrong voice for a question. Read only is the ordinary agent with
        # its writing and shell tools removed, refusing anything else rather than asking.
        disallowed = ['Bash', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit'] if mode == 'read' else []
        if extras.get('approval') and mode != 'edit':
            # Claude's own question tool needs the permission prompt, which only Edit files routes to
            # Frontier; elsewhere it would be refused, so Claude asks through Frontier's ask_user instead.
            disallowed.append('AskUserQuestion')
        if extras.get('worker'):
            disallowed += WORKER_FLOOR
        if extras.get('protect_env'):
            # The project keeps its secrets: Claude may not open .env files under any posture.
            disallowed += ['Read(./.env)', 'Read(./.env.*)', 'Read(**/.env)', 'Read(**/.env.*)']
        argv = [*launch, '-p', '--output-format', 'stream-json', '--verbose', '--model', model_name,
                '--permission-mode', {'read': 'dontAsk', 'edit': 'acceptEdits', 'auto': 'bypassPermissions'}[mode]]
        if extras.get('effort'):
            # Only ever the user's choice: Frontier leaves Claude's own effort alone, since its prompt cache is keyed on it.
            argv += ['--effort', extras['effort']]
        if disallowed:
            argv += ['--disallowedTools', *disallowed]
        if extras.get('steer'):
            # The prompt arrives as a stream-json message, and the input stays open so the user can add to the turn.
            argv += ['--input-format', 'stream-json']
        if extras.get('resume'):
            # Claude's own session continues, with its full internal state, instead of a replayed transcript.
            argv += ['--resume', extras['resume']]
        # The browser only looks at pages; asking the user before every click would stall the turn on
        # a card per step, so its tools are allowed outright under every posture. So are Frontier's own
        # question and task-board tools, which touch nothing in the project.
        allowed = (['mcp__frontier-browser'] if any(s['name'] == 'frontier-browser' for s in servers) else []) + \
                  ([f'mcp__frontier__{name}' for name in FRONTIER_TOOLS if not (extras.get('worker') and f'mcp__frontier__{name}' in WORKER_FLOOR)] if extras.get('approval') else [])
        if allowed:
            argv += ['--allowedTools', *allowed]
        if extras.get('mcp_config'):
            argv += ['--mcp-config', str(extras['mcp_config'])]
            if mode == 'edit' and extras.get('approval'):
                # Edits are accepted by the posture; anything else Claude would ask about is
                # routed to Frontier's approval tool and shown to the user instead of refused.
                argv += ['--permission-prompt-tool', 'mcp__frontier__approve']
        return argv
    if provider == 'codex_cli':
        # `-a` is a global flag and must precede the subcommand. Approvals are never waited on:
        # exec has no one to ask, so an unanswerable prompt would hang the turn to its timeout.
        argv = [*launch, '-a', 'never']
        if 'astra' in model_name.casefold():  # Every Astra version (gpt-6-astra, gpt-6.3-astra, …).
            # A user's Daybreak default is valid for compatible Codex sessions, but Astra rejects
            # it before starting. Override this invocation without changing their shared config.
            argv += ['-c', 'daybreak=false']
        elif extras.get('daybreak') is not None:
            # The agent's own switch: a Daybreak model is a plain model ID plus daybreak=true, since the
            # gpt-daybreak-*-latest aliases were retired. Overrides the shared config for this run only.
            argv += ['-c', f'daybreak={str(extras["daybreak"]).lower()}']
        if extras.get('effort'):
            argv += ['-c', f'model_reasoning_effort={toml_value(extras["effort"])}']
        if mode == 'edit' and not extras.get('outer_sandbox'):
            # Workspace-write is offline by default, independently of Frontier's
            # project network setting. Open projects need outbound access; restricted
            # projects may connect only once run_agent has installed their proxy.
            network = (extras.get('sandbox') or {}).get('network', 'open')
            network_access = network == 'open' or bool(extras.get('network_filter_active'))
            argv += ['-c', 'sandbox_workspace_write.network_access=' + str(network_access).lower()]
        own = codex_own_servers(extras.get('codex_home'))
        for server in servers:
            name = re.sub(r'[^A-Za-z0-9_-]', '_', server['name'])
            key = 'mcp_servers.' + name
            if name in own:
                # The user's Codex already runs a server by this name. Its fields and ours would merge into one entry,
                # and a url beside a command stops Codex before it starts ("url is not supported for stdio"). Theirs runs.
                pass
            elif server.get('transport') == 'http':
                argv += ['-c', f'{key}.url={toml_value(server["url"])}']
            else:
                command, args = windows_shim(server['command'], server.get('args') or [])
                argv += ['-c', f'{key}.command={toml_value(command)}', '-c', f'{key}.args={toml_value(args)}']
                if server.get('env'):
                    argv += ['-c', f'{key}.env={toml_value(server["env"])}']
            if server.get('trusted') or mode != 'read':
                # Exec has no one to approve a tool call, so under `-a never` Codex refuses any MCP tool that would ask.
                # Frontier's own servers always run unasked; a server the user added runs unasked once the turn may
                # act (Edit files, Full auto). Under Read only, only the tools that declare themselves read-only run.
                argv += ['-c', f'{key}.default_tools_approval_mode="approve"']
        if any(re.search('@playwright/mcp|agent-browser', ' '.join(s.get('args') or [])) for s in servers):
            # Codex's own browser plugins would reach for a browser of their own, whose per-site permission no one can
            # grant under exec, instead of the one handed to it. Off for this turn; the user's config is untouched.
            for plugin in CODEX_BROWSER_PLUGINS:
                argv += ['-c', f'plugins.{plugin}.enabled=false']
        if extras.get('resume'):
            # `exec resume` takes no -C or --sandbox: the working directory is the project, and the
            # sandbox is set through its config key.
            if mode != 'auto':
                argv += ['-c', 'sandbox_mode=' + toml_value('read-only' if mode == 'read' else codex_write_mode(extras))]
            argv += ['exec', '--json', 'resume', '--skip-git-repo-check', '--model', model_name, '--output-last-message', str(final_path)]
            argv += ['--dangerously-bypass-approvals-and-sandbox'] if mode == 'auto' else []
            return argv + [extras['resume'], '-']
        argv += ['exec', '--json', '--skip-git-repo-check', '--model', model_name, '-C', str(root), '--output-last-message', str(final_path)]
        argv += (['--dangerously-bypass-approvals-and-sandbox'] if mode == 'auto'
                 else ['--sandbox', 'read-only' if mode == 'read' else codex_write_mode(extras)])
        return argv + ['-']
    if provider == 'gemini_cli':
        # The conversation arrives on stdin as one stream-json message (agy_input): a command line cannot carry a long
        # conversation. Plan mode is agy's read only; Full auto approves every tool without asking.
        argv = [*launch, '--input-format', 'stream-json', '--output-format', 'stream-json', '--print=', '--model', model_name]
        return argv + (['--dangerously-skip-permissions'] if mode == 'auto' else ['--mode', 'plan' if mode == 'read' else 'accept-edits'])
    # --print-logs at error level: OpenCode exits on an internal error before its log file is flushed, so the
    # cause behind "Unexpected server error" is only ever on stderr (opencode_reason reads it from there).
    if extras.get('opencode_major', 1) >= 2:
        # OpenCode 2 runs turns on one shared background server by default, which never sees this process's
        # environment: the turn's MCP servers (OPENCODE_CONFIG_CONTENT), its signed-in account (XDG_DATA_HOME) and
        # Frontier's sandbox would all be lost. --standalone gives the turn a private server of its own.
        # Its effort rides on the model (provider/model#variant), and its log levels are lower case.
        model = model_name + (f'#{extras["effort"]}' if extras.get('effort') else '')
        argv = [*launch, 'run', '--standalone', '--format', 'json', '--print-logs', '--log-level', 'error', '--model', model,
                '--agent', 'plan' if mode == 'read' else 'build']
        if extras.get('resume'):
            argv += ['--session', extras['resume']]
        argv += ['--auto'] if mode == 'auto' else []
        if extras.get('slash'):
            # OpenCode 2 has no --command: the command goes as the message, the way its own screen takes it.
            slash = extras['slash']
            argv += [f'/{slash["name"]}' + (f' {slash["args"]}' if slash['args'] else '')]
        return argv
    argv = [*launch, 'run', '--format', 'json', '--print-logs', '--log-level', 'ERROR', '--model', model_name,
            '--agent', 'plan' if mode == 'read' else 'build']
    if extras.get('effort'):
        argv += ['--variant', extras['effort']]  # OpenCode's provider-specific reasoning effort.
    if extras.get('resume'):
        argv += ['--session', extras['resume']]
    if extras.get('slash'):
        # One of OpenCode's own commands (a project or user command, or a plugin's), its arguments on the command line.
        argv += ['--command', extras['slash']['name']] + ([extras['slash']['args']] if extras['slash']['args'] else [])
    return argv + (['--auto'] if mode == 'auto' else [])

SETTLE_AFTER = 60  # Seconds a tool may take to exit after its stream says the turn finished.

async def run_cli(argv, stdin_text, work, env=None, on_line=None, steer=None, finished=None):
    """Run an agent tool to completion, killing its whole tree on timeout or cancellation.

    Stderr comes back only so a spent subscription can be told apart from a broken install. It
    can echo the prompt, so callers classify it and it is never surfaced or stored. Output is read
    line by line as it arrives, and `on_line` sees each line of either stream, for the live view.
    """
    # A single event line can carry a whole file a tool read, far past asyncio's 64 KB line default.
    proc = await asyncio.create_subprocess_exec(*argv, cwd=work, env=child_env(**(env or {})), limit=1 << 26,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **child_flags())
    out, err = [], []
    done, forced, cut = asyncio.Event(), False, False

    async def settle():
        # Codex can finish its turn and then never exit, or exit while something it started (a Gradle daemon) still
        # holds its output open; either way the turn waited for good. Once it says it finished, it gets a while.
        nonlocal forced, cut
        await done.wait()
        try:
            async with asyncio.timeout(SETTLE_AFTER):
                await proc.wait()
        except TimeoutError:
            forced = True
            await terminate(proc)
        try:
            async with asyncio.timeout(5):
                await asyncio.shield(reading)
        except TimeoutError:
            forced = cut = True
            reading.cancel()

    async def feed():
        try:
            if stdin_text is not None:
                proc.stdin.write(stdin_text.encode('utf-8'))
                await proc.stdin.drain()
            if steer is not None:
                steer.stdin = proc.stdin  # Left open for messages handed in mid-turn.
            else:
                proc.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass  # The tool exited without reading everything; its output says why.

    async def pump(stream, sink):
        while line := await stream.readline():
            sink.append(line)
            if steer is not None and stream is proc.stdout and is_claude_result(line):
                steer.close()  # Claude waits for more input after its result; closing it ends the run.
            if finished and stream is proc.stdout and finished(line):
                done.set()
            if on_line:
                try:
                    on_line(line.decode('utf-8', errors='replace'))
                except Exception:  # The live view never takes a turn down.
                    logging.getLogger('frontier.broker').exception('live view line failed')

    reading = asyncio.ensure_future(asyncio.gather(feed(), pump(proc.stdout, out), pump(proc.stderr, err)))
    settling = asyncio.create_task(settle())
    try:
        try:
            await reading
        except asyncio.CancelledError:
            if not cut:
                raise
        await proc.wait()
    finally:
        settling.cancel()
        if steer is not None:
            steer.close()
        await terminate(proc)
    return 0 if forced else proc.returncode, b''.join(out).decode('utf-8', errors='replace'), b''.join(err).decode('utf-8', errors='replace')


ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')


def codex_turn_completed(line):
    return b'"type":"turn.completed"' in line[:40]


def codex_live(raw):
    """One line of the live view from one event of Codex's --json stream: its commands, MCP and web calls,
    file changes, reasoning and messages. Anything that is not an event (its stderr log) is not news."""
    try:
        event = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    if event.get('type') in ('error', 'turn.failed'):
        return (event.get('message') or (event.get('error') or {}).get('message') or '')[:600] or None
    item = event.get('item') or {}
    kind, started = item.get('type'), event.get('type') == 'item.started'
    if kind == 'command_execution':
        if started:
            return f'▸ {str(item.get("command") or "")[:600]}'
        output = ' '.join(str(item.get('aggregated_output') or '').split())
        return f'  ↳ exit {item.get("exit_code")}' + (f': {output[:400]}' if output else '')
    if kind == 'mcp_tool_call':
        if started:
            return f'▸ mcp: {item.get("server")}/{item.get("tool")} {brief(item.get("arguments"))}'.rstrip()
        return f'  ↳ {(item.get("error") or {}).get("message") if isinstance(item.get("error"), dict) else item.get("error") or item.get("status")}'[:600]
    if event.get('type') != 'item.completed':
        return None
    if kind == 'web_search':
        return f'▸ web search: {item.get("query") or ""}'[:600]
    if kind == 'file_change':
        return '▸ apply patch: ' + ', '.join(str(c.get('path')) for c in item.get('changes') or [] if isinstance(c, dict))[:600]
    if kind == 'collab_tool_call':
        return f'▸ collab: {item.get("tool") or ""}'[:600]
    if kind in ('reasoning', 'agent_message', 'error'):
        return (item.get('text') or item.get('message') or '').strip()[:600] or None
    return None

def brief(value):
    """A tool call's input in one line: the command, file, pattern or address it names."""
    if isinstance(value, dict):
        for key in ('command', 'CommandLine', 'cmd', 'file_path', 'filePath', 'AbsolutePath', 'TargetFile', 'path', 'pattern', 'url', 'query', 'description'):
            if isinstance(value.get(key), str) and value[key].strip():
                return ' '.join(value[key].split())[:200]
        value = json.dumps(value)[:200]
    return ' '.join(str(value or '').split())[:200]


def live_line(provider, raw, prompt):
    """What one line of a tool's output says it is doing, for a person to follow, or None."""
    text = ANSI.sub('', raw).strip()
    if not text:
        return None
    try:
        event = json.loads(text)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    lines = []
    if provider == 'claude_cli' and event.get('type') in ('assistant', 'user'):
        for item in (event.get('message') or {}).get('content') or []:
            if not isinstance(item, dict):
                continue
            if item.get('type') == 'tool_use':
                lines.append(f'▸ {item.get("name")}: {brief(item.get("input"))}')
            elif item.get('type') == 'text' and (item.get('text') or '').strip():
                lines.append(item['text'].strip()[:600])
            elif item.get('type') == 'tool_result':
                result = item.get('content')
                result = ' '.join(c.get('text', '') for c in result if isinstance(c, dict)) if isinstance(result, list) else str(result or '')
                first = next((line.strip() for line in result.splitlines() if line.strip()), '')
                if first:
                    lines.append(f'  ↳ {first[:200]}')
    elif provider == 'opencode_cli':
        part = event.get('part') or {}
        if part.get('type') == 'tool':
            lines.append(f'▸ {part.get("tool")}: {brief((part.get("state") or {}).get("input"))}')
        elif part.get('type') == 'text' and (part.get('text') or '').strip():
            lines.append(part['text'].strip()[:600])
    elif provider == 'gemini_cli':
        step = event.get('step_update') or {}
        if step.get('step_type') == 'tool' and step.get('state') == 'ACTIVE':
            lines.append(f'▸ {step.get("tool_name")}: {brief((step.get("tool_info") or {}).get("parameters"))}')
        elif step.get('step_type') == 'error_message':
            lines.append('⚠ agy hit an error and is retrying; its log in ~/.gemini/antigravity-cli/log says why.')
    elif provider == 'deepseek_harness':
        if event.get('type') == 'tool_call':
            lines.append(f'▸ {event.get("tool")}: {brief(event.get("input"))}')
        elif event.get('type') == 'text' and (event.get('text') or '').strip():
            lines.append(event['text'].strip()[:600])
    return '\n'.join(lines) or None

async def probe_cli(provider, env=None):
    """Confirm the tool runs, without a model call. Sign-in is only proven by a real turn."""
    with TemporaryDirectory(prefix='frontier-cli-') as directory:
        launch = resolve_cli(provider)
        environment = {**(env or {}), **({'ELECTRON_RUN_AS_NODE': '1'} if provider == 'deepseek_harness' and launch[0].lower().endswith('deepseek harness.exe') else {})}
        code, out, _ = await run_cli([*launch, '--version'], None, directory, environment)
    if code != 0:
        raise ProviderError(f'The {CLI_TOOLS[provider][2]} command line tool did not run. Reinstall it, then test again.')
    return out.strip()[:80]

def read_claude(out, err, code, provider):
    """Claude puts a refusal in its JSON and still exits nonzero, so the payload is read before
    the exit code: it names the reason, which the exit code cannot. Telling a spent subscription
    from one that was never signed in depends on it."""
    payload = None
    for line in reversed(out.splitlines()):  # The stream's closing `result` event, or the single object of --output-format json.
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get('type', 'result') == 'result':
            payload = event
            break
    if payload is None:
        if code != 0:
            raise cli_exit_error(provider, code, out, err)
        raise ProviderError(f'{CLI_TOOLS[provider][2]} returned output that could not be read.')
    if payload.get('is_error') or code != 0:
        if is_exhausted(payload.get('result'), err):
            raise exhausted_error(provider)
        # Claude's own words for what went wrong: a model it cannot use, a prompt too long, a
        # policy refusal. Guessing "sign in" when the login is fine sends the user the wrong way.
        reason = ' '.join(str(payload.get('result') or '').split())[:400]
        if re.search(r'issue with the selected model|unrecognized_model|may not exist or you may not have access', reason + ' ' + (err or ''), re.I):
            raise ProviderError(f'{CLI_TOOLS[provider][2]} does not recognise the model identifier on this row. Use the name the tool itself accepts, such as sonnet, opus, haiku or fable, in Settings → Agents & Providers. Claude said: {reason}')
        if re.search(r'not logged in|/login|please log in|not authenticated|invalid api key', reason, re.I):
            raise ProviderError(f'{CLI_TOOLS[provider][2]} is not signed in ({reason}). Run it once in a terminal to sign in, then try again.')
        if reason:
            raise ProviderError(f'{CLI_TOOLS[provider][2]} stopped this turn: {reason}')
        raise ProviderError(f'{CLI_TOOLS[provider][2]} could not complete this turn (exit code {code}). Run it once in a terminal to see why; a sign-in problem shows there.')
    usage = payload.get('usage') or {}
    # A message handed in mid-turn that reached Claude only as it finished is answered as a short turn of its own:
    # both answers are the reply.
    answers = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get('type') == 'result' and not event.get('is_error') and event.get('result'):
            answers.append(event['result'])
    # Claude counts cached input apart from input_tokens; the other tools count it inside, so it is added here.
    cached, sent = usage.get('cache_read_input_tokens'), usage.get('input_tokens')
    if sent is not None:
        sent += (cached or 0) + (usage.get('cache_creation_input_tokens') or 0)
    return AgentResult('\n\n'.join(answers) or payload.get('result') or '', sent, usage.get('output_tokens'), session_id=payload.get('session_id'), cached_tokens=cached)


def claude_input(text):
    """One user message in Claude's stream-json input."""
    return json.dumps({'type': 'user', 'message': {'role': 'user', 'content': text}}) + '\n'


def is_claude_result(line):
    """Claude's closing result event; its keys come in no fixed order."""
    if b'"result"' not in line:
        return False
    try:
        event = json.loads(line)
    except ValueError:
        return False
    return isinstance(event, dict) and event.get('type') == 'result'


class Steer:
    """The open input of a running Claude turn. A message pushed here reaches the agent at its next step;
    the input closes when Claude reports its result, after which nothing more can be handed in."""
    def __init__(self):
        self.stdin = None

    def push(self, text):
        if self.stdin is None or self.stdin.is_closing():
            return False
        try:
            self.stdin.write(claude_input(text).encode('utf-8'))
        except (BrokenPipeError, ConnectionResetError, RuntimeError):
            return False
        return True

    def close(self):
        if self.stdin is not None and not self.stdin.is_closing():
            self.stdin.close()
        self.stdin = None


def agy_input(prompt):
    """The conversation as the one stream-json message agy reads from standard input."""
    return json.dumps({'event': 'user', 'message': {'content': prompt}}) + '\n'


def read_gemini(out, err, code, provider):
    """agy streams events; the last `result` event carries the reply, its status, any error, and the usage."""
    result, steps = {}, {}
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get('event') == 'result':
            result = event.get('result') or {}
        step = event.get('step_update') or {}
        if step.get('step_type') == 'agent_response' and step.get('text_delta'):
            steps[step.get('step_index')] = steps.get(step.get('step_index'), '') + step['text_delta']
    # Plan mode answers, then answers again after reviewing its plan; `response` joins both. The last answer is the reply.
    spoken = [text for _, text in sorted(steps.items(), key=lambda item: item[0] or 0) if text.strip()]
    reply = (spoken[-1] if spoken else result.get('response') or '').strip()
    if not reply or result.get('status') == 'ERROR':
        if is_exhausted(result.get('error') or '', err):
            raise exhausted_error(provider)
        if result.get('error'):
            raise cli_exit_error(provider, code, '', err, result['error'])
        if code != 0:
            raise cli_exit_error(provider, code, out, err)
        raise ProviderError(f'{CLI_TOOLS[provider][2]} returned no message. Run `agy` once in a terminal to confirm it is signed in.')
    usage = result.get('usage') or {}
    return AgentResult(reply, usage.get('input_tokens') or None, usage.get('output_tokens') or None)

def opencode_events(out):
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event

def opencode_failure(out):
    """The message of the last error event OpenCode reported, or ''."""
    failure = ''
    for event in opencode_events(out):
        if event.get('type') == 'error':
            error = event.get('error') or {}
            failure = str((error.get('data') or {}).get('message') or error.get('message') or json.dumps(error))
    return failure

OPENCODE_ERROR_LINE = re.compile(r'level=ERROR\b.*?\berror="((?:[^"\\]|\\.)*)"')
OPENCODE_PLUGIN = re.compile(r'opencode[\\/]+packages[\\/]+(@?[\w.-]+(?:[\\/]+[\w.-]+)?)@')

def opencode_reason(out, err):
    """OpenCode's error event, plus the cause it printed to stderr when the event only says "Unexpected server
    error". That message alone named nothing to fix: a broken OpenCode plugin failed every turn of every OpenCode
    model with it, and the cause was only in the log line OpenCode prints before it exits."""
    failure = opencode_failure(out)
    if 'unexpected server error' not in failure.lower():
        return failure
    found = OPENCODE_ERROR_LINE.findall(err or '')
    if not found:
        return failure
    detail = found[-1].replace('\\\\', '\\').replace('\\n', '\n')
    plugin = OPENCODE_PLUGIN.search(detail)
    first = next((line.strip() for line in detail.splitlines() if line.strip()), '')
    where = f'the OpenCode plugin {plugin.group(1).replace(chr(92), "/")} failed: ' if plugin else ''
    return f'{failure.rstrip(".")} ({where}{first[:240]}). Turning that plugin off in opencode.json lets the turn run' if plugin \
        else f'{failure.rstrip(".")} ({first[:300]})'

def read_opencode(out, err, provider):
    """Newline-delimited events: the reply is every text part, usage the step totals."""
    text, input_tokens, output_tokens, cached = '', 0, 0, 0
    failure = opencode_reason(out, err)  # OpenCode reports a refusal as an event, not always an exit code.
    for event in opencode_events(out):
        part = event.get('part') or {}
        if part.get('type') == 'text':
            text += part.get('text') or ''
        tokens = part.get('tokens') or {}
        cache = tokens.get('cache') or {}  # OpenCode, like Claude, counts cached input apart from `input`.
        cached += cache.get('read') or 0
        input_tokens += (tokens.get('input') or 0) + (cache.get('read') or 0) + (cache.get('write') or 0)
        output_tokens += tokens.get('output') or 0
    if not text.strip():
        if failure:
            raise cli_exit_error(provider, 0, '', err, failure)
        raise ProviderError(f'{CLI_TOOLS[provider][2]} returned no message. Confirm the subscription is signed in.')
    session = next((e.get('sessionID') for e in opencode_events(out) if e.get('sessionID')), None)
    return AgentResult(text, input_tokens or None, output_tokens or None, session_id=session, cached_tokens=cached or None)

def dsh_credential_hint():
    """Why DeepSeek Harness headless had no credential. Without the npm copy, turns run on the desktop app's built-in copy, which cannot use the sign-in."""
    if locate('deepseek_harness') is None:
        return ('DeepSeek Harness headless has no credential. Frontier is running the copy built into the DeepSeek Harness app, which cannot use your DeepSeek sign-in. '
                'Install the npm copy (npm install -g @deepseek-ai/dsh@0.2.0-rc.2), then set agent-default-model to provider deepseek-account in ~/.dsh/profiles/headless/cordis.patch.yml.')
    return ('DeepSeek Harness headless has no credential. Its headless profile is separate from the app: in ~/.dsh/profiles/headless/cordis.patch.yml set agent-default-model '
            'to provider deepseek-account (your sign-in), or give the deepseek-official route a DeepSeek API key.')


def read_output(provider, code, out, err, prompt, final):
    """The reply from a finished tool run, or the ProviderError saying why there is none."""
    if provider == 'claude_cli':
        return read_claude(out, err, code, provider)
    if provider == 'gemini_cli':
        return read_gemini(out, err, code, provider)
    if provider == 'deepseek_harness':
        events = list(opencode_events(out))
        if code != 0:
            reasons = [e.get('reason') for e in events if e.get('type') == 'status' and e.get('phase') == 'turn_end']
            reason = reasons[-1] if reasons else None
            error = reason.get('error') if isinstance(reason, dict) else None
            if isinstance(error, dict) and error.get('code') in ('MISSING_CREDENTIAL', 'ACCOUNT_SIGN_IN_REQUIRED'):
                raise ProviderError(dsh_credential_hint())
            if is_exhausted(strip_echo(out, prompt), err):
                raise exhausted_error(provider)
            raise cli_exit_error(provider, code, strip_echo(out, prompt), err)
        answer = next((e.get('text') for e in reversed(events) if e.get('type') == 'final'), None)
        if not isinstance(answer, str) or not answer.strip():
            raise ProviderError('DeepSeek Harness returned no final answer. Check its headless profile and credentials.')
        session = next((e.get('sessionId') for e in events if e.get('type') == 'session'), None)
        return AgentResult(answer, None, None, session_id=session)
    if code != 0:
        raise cli_exit_error(provider, code, strip_echo(out, prompt), err, opencode_reason(out, err) if provider == 'opencode_cli' else codex_reason(out) if provider == 'codex_cli' else '')
    if provider == 'opencode_cli':
        return read_opencode(out, err, provider)
    return read_codex(out, err, prompt, final, provider)


def codex_reason(out):
    """Codex's own message for a failed turn, from its --json stream."""
    failed = [e for e in opencode_events(out) if e.get('type') == 'turn.failed']
    return str(((failed[-1].get('error') or {}).get('message') if failed else '') or '')


def read_codex(out, err, prompt, final, provider='codex_cli'):
    """Codex's --json stream names its session in its first event and its usage in the last; its answer is the
    last message it wrote to the final file, or failing that its last final-answer message."""
    events = list(opencode_events(out))
    messages = [e['item'].get('text') or '' for e in events if e.get('type') == 'item.completed' and (e.get('item') or {}).get('type') == 'agent_message']
    text = final.read_text(encoding='utf-8') if final.is_file() else ''
    text = text if text.strip() else (messages[-1] if messages else '')
    if not text.strip():
        reason = codex_reason(out)
        if reason:
            raise cli_exit_error(provider, 0, strip_echo(out, prompt), err, reason)
        if is_exhausted(strip_echo(out, prompt), err):
            raise exhausted_error(provider)
        raise ProviderError(f'{CLI_TOOLS[provider][2]} returned no final message. Confirm the subscription is signed in.')
    session = next((e.get('thread_id') for e in events if e.get('type') == 'thread.started'), None)
    usage = next((e.get('usage') or {} for e in reversed(events) if e.get('type') == 'turn.completed'), {})
    return AgentResult(text, usage.get('input_tokens'), usage.get('output_tokens'), session_id=session, cached_tokens=usage.get('cached_input_tokens'))

class ModelBroker:
    def __init__(self, store: Store):
        self.store = store
        # ponytail: in process, because a lost cooldown costs one two-second probe against a
        # subscription that turns out to still be spent. Move it to the store if that ever shows.
        self.cooldowns = {}
        self.confined = 0  # Turns running under the file sandbox; while any do, the API checks its callers' integrity.

    def accounts_for(self, tenant_id, config):
        """Every connected subscription that can take this turn, the selected one first.

        A second subscription is a second model row on the same provider and model name, so
        switching between them needs no separate concept. One inside its cooldown goes last
        rather than missing, so a turn never fails for want of a login that only might be spent.
        """
        if config['provider'] == 'deepseek_harness':
            return [config]  # Every row uses the same configured headless profile.
        siblings = [m for m in self.store.list(tenant_id, 'models')
                    if m['id'] != config['id'] and m['provider'] == config['provider'] and m['model_name'] == config['model_name']]
        ordered = [config] + sorted(siblings, key=lambda m: m.get('created_at') or '')
        return sorted(ordered, key=lambda m: cooling(self, tenant_id, m['id']))

    def pooled(self, tenant_id, config):
        """This model and every other connected one that draws on the same quota."""
        pool = subscription_of(config)
        return [config] + [m for m in self.store.list(tenant_id, 'models') if m['id'] != config['id'] and subscription_of(m) == pool]

    async def invoke_agent(self, tenant_id, config, prompt, mode, root, extras=None):
        """Take one turn, trying each connected subscription until one still has usage left."""
        candidates = self.accounts_for(tenant_id, config)
        for index, candidate in enumerate(candidates):
            try:
                result = await self.run_agent(tenant_id, candidate, prompt, mode, root, extras)
            except ProviderError as exc:
                if exc.exhausted:
                    # Rested even when it is the last login, so Adaptive and the fallback stop picking a spent agent first.
                    # So is every model drawing on the same quota: the next one would only find it spent too.
                    until = time.monotonic() + COOLDOWN_SECONDS
                    for model in self.pooled(tenant_id, candidate):
                        self.cooldowns[(tenant_id, model['id'])] = until
                if not exc.exhausted or index == len(candidates)-1:
                    raise
                continue
            for model in self.pooled(tenant_id, candidate):
                self.cooldowns.pop((tenant_id, model['id']), None)  # The quota is evidently not spent.
            result.served_by = candidate['id']
            return result

    async def run_agent(self, tenant_id, config, prompt, mode, root, extras=None):
        """One turn, inside Frontier's sandbox when the project asks for one: the tool at low integrity so it
        can write only the project (and its own settings), and its network through a filter."""
        from . import sandbox
        policy = (extras or {}).get('sandbox')
        if not policy or (not policy['files'] and policy['network'] == 'open'):
            return await self.run_tool(tenant_id, config, prompt, mode, root, extras)
        extras, added, net = dict(extras), {}, None
        # Codex under Read only keeps its own read-only sandbox, which is stricter than confining writes to the folder.
        if policy['files'] and not (config['provider'] == 'codex_cli' and mode == 'read'):
            login = next(iter(account_env(self.store, tenant_id, config).values()), None)
            added.update(await asyncio.to_thread(sandbox.prepare, self.store.directory, root, config['provider'], login))
            extras.update(argv_prefix=sandbox.launcher(), scratch_dir=added['TEMP'], outer_sandbox=True)
        if policy['network'] != 'open':
            net = sandbox.NetworkFilter(sandbox.PROVIDER_HOSTS.get(config['provider'], []) + sandbox.tool_hosts(extras.get('mcp_servers'))
                                        + (policy['allow'] if policy['network'] == 'allowlist' else []))
            added.update(sandbox.proxy_env(await net.start()))
            extras['network_filter_active'] = True
        extras['sandbox_env'] = added
        self.confined += 1 if extras.get('outer_sandbox') else 0
        try:
            result = await self.run_tool(tenant_id, config, prompt, mode, root, extras)
        except ProviderError as exc:
            if net and net.blocked:
                raise ProviderError(f'{exc} The sandbox refused network access to {", ".join(net.blocked[:8])}.',
                                    exc.retryable, exc.exhausted, exc.worked, exc.model_unavailable) from None
            raise
        finally:
            self.confined -= 1 if extras.get('outer_sandbox') else 0
            if net:
                await net.stop()
        result.blocked = list(net.blocked) if net else []
        return result

    async def run_tool(self, tenant_id, config, prompt, mode, root, extras=None):
        """Launch one agent against the project folder and return what it said.

        The folder is the working directory, so the tool's own file and shell tools reach the
        project directly and nothing has to be applied afterwards. The scratch directory exists
        only for Codex, which writes its final message to a file rather than to its output.
        """
        provider = config['provider']
        launch = resolve_cli(provider)
        env = account_env(self.store, tenant_id, config)
        if provider == 'deepseek_harness' and launch[0].lower().endswith('deepseek harness.exe'):
            env['ELECTRON_RUN_AS_NODE'] = '1'
        extras = dict(extras or {})
        env.update(extras.get('sandbox_env') or {})
        with TemporaryDirectory(prefix='frontier-turn-', dir=extras.get('scratch_dir')) as scratch:
            final = Path(scratch)/'final.txt'
            servers = extras.get('mcp_servers') or []
            if provider == 'claude_cli' and (servers or extras.get('approval')):
                config_path = Path(scratch)/'mcp.json'
                config_path.write_text(json.dumps(mcp_config_for_claude(servers, extras.get('approval'))), encoding='utf-8')
                extras['mcp_config'] = config_path
            if provider in ('codex_cli', 'opencode_cli') and extras.get('approval'):
                # The same server with only the task board: these tools cannot hold a turn open for a question.
                approval = extras['approval']
                servers = servers + [{'name': 'frontier', 'transport': 'stdio', 'trusted': True, 'command': approval['command'][0], 'args': approval['command'][1:],
                                      'env': {'FRONTIER_URL': approval['url'], 'FRONTIER_TOKEN': approval['token'], 'FRONTIER_TOOLS': 'board', **approval.get('env', {})}}]
                extras['mcp_servers'] = servers
            if provider == 'opencode_cli' and servers:
                env['OPENCODE_CONFIG_CONTENT'] = json.dumps(mcp_config_for_opencode(servers))
            # A turn names its effort; a call that does not (a team's lead, a summary) runs at the agent's default.
            extras['effort'] = valid_effort(provider, extras['effort'] if 'effort' in extras else config.get('effort'))
            extras['daybreak'] = config.get('daybreak')
            extras['codex_home'] = env.get('CODEX_HOME') or str(Path.home()/'.codex')
            if provider == 'opencode_cli':
                extras['opencode_major'] = await asyncio.to_thread(opencode_major, launch)
            argv = [*(extras.get('argv_prefix') or []), *agent_argv(provider, launch, config['model_name'], mode, root, final, extras)]
            try:
                async with asyncio.timeout(extras.get('timeout') or TURN_TIMEOUT):
                    live = extras.get('live')
                    format_live = codex_live if provider == 'codex_cli' else lambda raw: live_line(provider, raw, prompt)
                    steer = extras.get('steer') if provider == 'claude_cli' else None
                    stdin_text = agy_input(prompt) if provider == 'gemini_cli' else claude_input(prompt) if steer else prompt
                    code, out, err = await run_cli(argv, stdin_text, root, env,
                                                   (lambda raw: (line := format_live(raw)) and live(line)) if live else None, steer,
                                                   codex_turn_completed if provider == 'codex_cli' else None)
                # A tool may echo the conversation; words like 'quota' in it must not read as the tool running out.
                err = strip_echo(err, prompt)
            except TimeoutError:
                limit = (extras.get('timeout') or TURN_TIMEOUT) // 60
                raise ProviderError(f'{CLI_TOOLS[provider][2]} was still working after {limit} minutes and was stopped. Anything it had already written to the folder is still there. A project whose checks run longer can raise the limit in Project settings.', worked=True) from None
            if provider == 'claude_cli':
                remember_commands(self.store, tenant_id, out)
            try:
                return read_output(provider, code, out, err, prompt, final)
            except ProviderError:
                # The tool's stderr stays out of the conversation, but its tail goes to the local
                # backend log so a failed turn can be diagnosed on this machine.
                logging.getLogger('frontier.broker').warning('%s turn failed (exit %s). stderr tail: %s', CLI_TOOLS[provider][2], code, ' '.join((err or '')[-(8000 if provider == 'opencode_cli' else 1500):].split()))
                if provider == 'opencode_cli':
                    # OpenCode's own error event carries more than the one-line message the turn shows.
                    errors = [e for e in opencode_events(out) if e.get('type') == 'error']
                    logging.getLogger('frontier.broker').warning('OpenCode error event: %s', json.dumps(errors[-1])[:3000] if errors else '(none)')
                raise
