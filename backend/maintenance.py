"""Keeping the agent tools current, and bringing conversations from their own histories into Frontier."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
import zipfile
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from . import localprocess
from .broker import CLI_TOOLS, ProviderError, probe_cli, resolve_cli
from .localprocess import child_env, child_flags, terminate
from .store import now, uid

# npm packages Frontier can update. The Antigravity CLI is a native install that updates itself (`agy update`).
# OpenCode 2 is @opencode/cli; the old opencode-ai package stopped at 1.x, so an install of it is not updated from here
# (npm cannot put @opencode/cli's `opencode` over opencode-ai's). OpenCode's native install updates itself.
PACKAGES = {'claude_cli': '@anthropic-ai/claude-code', 'codex_cli': '@openai/codex', 'opencode_cli': '@opencode/cli'}


def opencode_native(launch):
    """An OpenCode from its own installer (~/.opencode/bin), which updates itself with `opencode upgrade`."""
    return bool(launch) and Path(launch[0]).parent == Path.home()/'.opencode'/'bin'


def updatable(provider, launch):
    if provider == 'opencode_cli':
        return opencode_native(launch) or any('@opencode' in part for part in launch)
    return provider in PACKAGES and any('node_modules' in part or 'npm' in part.lower() for part in launch)


def npm_argv():
    npm, node = shutil.which('npm'), shutil.which('node')
    cli = Path(npm).parent/'node_modules/npm/bin/npm-cli.js' if npm else None
    if not node or not cli or not cli.exists():
        raise ProviderError('Node.js and npm are needed to check or update the agent tools.')
    return [node, str(cli)]


async def npm(*args, timeout=60):
    try:
        code, out, err = await localprocess.run([*npm_argv(), *args], timeout, env=child_env(NO_COLOR='1', NO_UPDATE_NOTIFIER='1'))
    except TimeoutError:
        raise ProviderError('npm did not answer in time.') from None
    return code, out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace')


async def versions():
    """Installed and latest version of each agent tool, and whether an update is possible from here."""
    async def one(provider):
        label = CLI_TOOLS[provider][2]
        row = {'provider': provider, 'label': label, 'installed': None, 'latest': None, 'updatable': False, 'error': None}
        try:
            row['installed'] = re.search(r'\d+\.\d+(\.\d+)?', await probe_cli(provider)).group(0)
        except (ProviderError, AttributeError) as exc:
            row['error'] = str(exc) if isinstance(exc, ProviderError) else 'Version not recognised.'
            return row
        try:
            launch = resolve_cli(provider)
            row['updatable'] = updatable(provider, launch)
            code, out, _ = await npm('view', PACKAGES[provider], 'version', timeout=30) if provider in PACKAGES else (1, '', '')
            if code == 0 and out.strip():
                row['latest'] = out.strip().splitlines()[-1]
        except ProviderError as exc:
            row['error'] = str(exc)
        return row
    return await asyncio.gather(*(one(p) for p in CLI_TOOLS))


async def update(provider):
    if provider not in PACKAGES:
        raise ProviderError('Unknown tool.')
    launch = resolve_cli(provider)
    if provider == 'opencode_cli' and opencode_native(launch):
        try:
            code, out, err = await localprocess.run([*launch, 'upgrade'], 600, env=child_env(NO_COLOR='1'))
        except TimeoutError:
            raise ProviderError('OpenCode did not finish upgrading in time.') from None
        if code != 0:
            raise ProviderError(f'OpenCode could not upgrade itself: {(err or out).decode("utf-8", "replace").strip()[:600]}')
        return await probe_cli(provider)
    if not updatable(provider, launch):
        raise ProviderError(f'This {CLI_TOOLS[provider][2]} was not installed in a way Frontier can update; update it with its own installer.')
    code, out, err = await npm('install', '-g', f'{PACKAGES[provider]}@latest', timeout=600)
    if code != 0:
        raise ProviderError(f'npm could not update {CLI_TOOLS[provider][2]}: {(err or out).strip()[:600]}')
    return await probe_cli(provider)


# ── Importing past conversations ──

def claude_slug(root):
    return re.sub(r'[^A-Za-z0-9]', '-', str(root))


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(part.get('text', '') for part in content if isinstance(part, dict) and part.get('type') in ('text', 'input_text', 'output_text'))
    return ''


def claude_folder(root):
    """Claude Code keeps one JSONL per conversation under ~/.claude/projects/<slug>/."""
    return Path.home()/'.claude'/'projects'/claude_slug(root)


def claude_conversation(file):
    """One Claude Code conversation file, or None if it is not one someone had."""
    messages, title, first_at = [], None, None
    for line in file.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = record.get('type')
        if kind == 'user' and not messages and record.get('entrypoint') == 'sdk-cli':
            break  # Started by `claude -p`, as Frontier's own turns are: not a conversation someone had.
        if kind == 'custom-title':
            title = record.get('customTitle') or record.get('title') or title
        if record.get('isSidechain') or record.get('isMeta') or kind not in ('user', 'assistant'):
            continue
        text = text_of((record.get('message') or {}).get('content')).strip()
        if not text or text.startswith(('<command-name>', '<local-command', '<system-reminder>')):
            continue
        stamp = record.get('timestamp') or now()
        first_at = first_at or stamp
        if kind == 'user' and (messages and messages[-1]['role'] == 'user'):
            continue  # Tool results echo as user records; keep the human's own message.
        messages.append({'id': uid(), 'role': kind, 'content': text[:40000], 'created_at': stamp,
                         **({'status': 'complete', 'finished_at': stamp, 'model_name': 'Claude Code (imported)', 'provider': 'claude_cli', 'changes': []} if kind == 'assistant' else {})})
    if sum(1 for m in messages if m['role'] == 'user') >= 1 and any(m['role'] == 'assistant' for m in messages):
        return {'source': 'claude', 'key': file.stem, 'name': (title or next(m['content'] for m in messages if m['role'] == 'user').splitlines()[0])[:80],
                'messages': messages, 'created_at': first_at or now()}
    return None


def read_claude(root):
    folder = claude_folder(root)
    if not folder.is_dir():
        return []
    found = (claude_conversation(file) for file in sorted(folder.glob('*.jsonl'), key=lambda f: f.stat().st_mtime))
    return [item for item in found if item]


def codex_session(file):
    """The session_meta payload heading a Codex rollout file; None if unreadable, not a session, or a `codex exec` run."""
    try:
        with file.open(encoding='utf-8', errors='replace') as handle:
            head = json.loads(handle.readline() or '{}')
    except (OSError, json.JSONDecodeError):
        return None
    meta = head.get('payload') or {}
    return meta if head.get('type') == 'session_meta' and meta.get('originator') != 'codex_exec' else None


def read_codex(root):
    """Codex writes rollouts under ~/.codex/sessions/YYYY/MM/DD/, each naming its cwd in the first record."""
    base = Path.home()/'.codex'/'sessions'
    if not base.is_dir():
        return []
    wanted = str(Path(root).resolve()).lower()
    found = []
    for file in sorted(base.rglob('*.jsonl'), key=lambda f: f.stat().st_mtime):
        meta = codex_session(file)
        if meta is None or str(Path(meta.get('cwd') or '').resolve()).lower() != wanted:
            continue
        messages = []
        for line in file.read_text(encoding='utf-8', errors='replace').splitlines()[1:]:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload = record.get('payload') or {}
            if record.get('type') != 'response_item' or payload.get('type') != 'message' or payload.get('role') not in ('user', 'assistant'):
                continue
            text = text_of(payload.get('content')).strip()
            if not text or text.startswith('<'):
                continue  # Environment and plugin notices arrive as user messages wrapped in tags.
            stamp = record.get('timestamp') or now()
            if payload['role'] == 'user' and messages and messages[-1]['role'] == 'user':
                messages[-1]['content'] += '\n\n' + text[:40000]
                continue
            messages.append({'id': uid(), 'role': payload['role'], 'content': text[:40000], 'created_at': stamp,
                             **({'status': 'complete', 'finished_at': stamp, 'model_name': 'Codex (imported)', 'provider': 'codex_cli', 'changes': []} if payload['role'] == 'assistant' else {})})
        if any(m['role'] == 'user' for m in messages) and any(m['role'] == 'assistant' for m in messages):
            found.append({'source': 'codex', 'key': meta.get('id') or file.stem, 'name': next(m['content'] for m in messages if m['role'] == 'user').splitlines()[0][:80],
                          'messages': messages, 'created_at': meta.get('timestamp') or now()})
    return found


def opencode_db():
    """OpenCode keeps every conversation in one SQLite file under its data folder."""
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local'/'share')/'opencode'/'opencode.db'


def stamp_of(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms/1000, timezone.utc).isoformat() if ms else now()


def read_opencode(root):
    """OpenCode's top-level conversations in this folder (subagent sessions have a parent and are skipped)."""
    file = opencode_db()
    if not file.is_file():
        return []
    wanted = str(Path(root).resolve()).lower()
    try:
        db = sqlite3.connect(f'{file.as_uri()}?mode=ro', uri=True)
    except sqlite3.Error:
        return []
    found = []
    try:
        sessions = db.execute('SELECT id, directory, title, time_created FROM session WHERE parent_id IS NULL AND time_archived IS NULL ORDER BY time_updated').fetchall()
        for sid, directory, title, created in sessions:
            if str(Path(directory or '').resolve()).lower() != wanted:
                continue
            texts = {}
            for message_id, data in db.execute('SELECT message_id, data FROM part WHERE session_id = ? ORDER BY time_created', (sid,)):
                part = json.loads(data)
                if part.get('type') == 'text' and not part.get('synthetic') and part.get('text', '').strip():
                    texts.setdefault(message_id, []).append(part['text'].strip())
            messages = []
            for message_id, data, at in db.execute('SELECT id, data, time_created FROM message WHERE session_id = ? ORDER BY time_created', (sid,)):
                role = json.loads(data).get('role')
                text = '\n\n'.join(texts.get(message_id, []))
                if role not in ('user', 'assistant') or not text:
                    continue
                if messages and messages[-1]['role'] == role:
                    messages[-1]['content'] = (messages[-1]['content'] + '\n\n' + text)[:40000]  # One reply spans many steps.
                    continue
                stamp = stamp_of(at)
                messages.append({'id': uid(), 'role': role, 'content': text[:40000], 'created_at': stamp,
                                 **({'status': 'complete', 'finished_at': stamp, 'model_name': 'OpenCode (imported)', 'provider': 'opencode_cli', 'changes': []} if role == 'assistant' else {})})
            if any(m['role'] == 'user' for m in messages) and any(m['role'] == 'assistant' for m in messages):
                found.append({'source': 'opencode', 'key': sid, 'name': (title or next(m['content'] for m in messages if m['role'] == 'user').splitlines()[0])[:80],
                              'messages': messages, 'created_at': stamp_of(created)})
    except (sqlite3.Error, json.JSONDecodeError):
        return found  # A database from a newer OpenCode that reads differently: keep what was read.
    finally:
        db.close()
    return found


def own_sessions(store, tenant_id):
    """Tool sessions Frontier's own turns made or imported: listing them again would duplicate a conversation."""
    rows = store.list(tenant_id, 'sessions')
    return {s['imported_key'] for s in rows if s.get('imported_key')} | {f'{source}:{s["native"]["id"]}' for s in rows if s.get('native')
                                                                       for source, provider in PROVIDER_OF.items() if provider == s['native'].get('provider')}


def import_history(store, tenant_id, project, sources=('claude', 'codex', 'opencode')):
    """Conversations the tools kept about this folder become sessions here, once each."""
    existing = own_sessions(store, tenant_id)
    imported = []
    for source in sources:
        for item in READERS[source](project['root']):
            if f'{source}:{item["key"]}' in existing:
                continue
            session = import_item(store, tenant_id, project, source, item)
            imported.append({'id': session['id'], 'name': session['name'], 'source': source, 'messages': len(item['messages'])})
    return imported


READERS = {'claude': read_claude, 'codex': read_codex, 'opencode': read_opencode}
PROVIDER_OF = {'claude': 'claude_cli', 'codex': 'codex_cli', 'opencode': 'opencode_cli'}


# ── Claude Chat (claude.ai) ──
# Those conversations live on Anthropic's servers, not this computer. Settings → Privacy → Export data
# on claude.ai emails a zip holding conversations.json; Frontier keeps that file per workspace.

def chat_export_file(store, tenant_id):
    return store.directory/'claude-chat'/(re.sub(r'[^A-Za-z0-9_-]', '_', tenant_id) + '.json')


def chat_records(data):
    """The conversations in one decoded JSON file: a list of them, or a single one."""
    found = data if isinstance(data, list) else [data]
    return [c for c in found if isinstance(c, dict) and 'chat_messages' in c and c.get('uuid')]


def save_chat_export(store, tenant_id, raw):
    """A claude.ai export kept for the resume picker: the zip (or any of its parts), or a JSON file from it.
    Each upload merges into what came before by conversation id, so parts and later exports add up."""
    blobs = [raw]
    if raw[:2] == b'PK':
        try:
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                blobs = [archive.read(n) for n in archive.namelist() if n.lower().endswith('.json')]
        except zipfile.BadZipFile:
            raise ValueError('That file is not a readable zip.') from None
    found = []
    for blob in blobs:
        try:
            found += chat_records(json.loads(blob.decode('utf-8-sig')))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    if not found:
        raise ValueError('No Claude Chat conversations were found in that file. Upload the conversations zip from your claude.ai export.')
    file = chat_export_file(store, tenant_id)
    file.parent.mkdir(exist_ok=True)
    merged = {c['uuid']: c for c in (chat_records(json.loads(file.read_text(encoding='utf-8'))) if file.is_file() else [])}
    merged.update((c['uuid'], c) for c in found)
    file.write_text(json.dumps(list(merged.values())), encoding='utf-8')
    return len(read_chat_export(store, tenant_id))


def chat_conversation(raw):
    """One claude.ai conversation in the shape the importer takes, or None without both sides speaking."""
    messages = []
    for m in raw.get('chat_messages') or []:
        role = {'human': 'user', 'assistant': 'assistant'}.get(m.get('sender'))
        parts = [c.get('text', '') for c in m.get('content') or [] if isinstance(c, dict) and c.get('type') == 'text']
        text = ('\n\n'.join(p for p in parts if p) or m.get('text') or '').strip()
        for a in m.get('attachments') or []:  # Pasted and uploaded text comes as extracted_content.
            if a.get('extracted_content'):
                text += f"\n\n[Attached {a.get('file_name') or 'file'}]\n{a['extracted_content']}"
        if not role or not text:
            continue
        stamp = m.get('created_at') or raw.get('created_at') or now()
        if messages and messages[-1]['role'] == role:
            messages[-1]['content'] = (messages[-1]['content'] + '\n\n' + text)[:40000]
            continue
        messages.append({'id': uid(), 'role': role, 'content': text[:40000], 'created_at': stamp,
                         **({'status': 'complete', 'finished_at': stamp, 'model_name': 'Claude Chat (imported)', 'provider': 'claude_chat', 'changes': []} if role == 'assistant' else {})})
    if not raw.get('uuid') or not (any(m['role'] == 'user' for m in messages) and any(m['role'] == 'assistant' for m in messages)):
        return None
    first = next(m['content'] for m in messages if m['role'] == 'user')
    return {'source': 'claude_chat', 'key': raw['uuid'], 'name': ((raw.get('name') or '').strip() or first.splitlines()[0])[:80],
            'messages': messages, 'created_at': raw.get('created_at') or messages[0]['created_at']}


@lru_cache(maxsize=4)
def _chat_items(path, mtime):
    found = (chat_conversation(c) for c in chat_records(json.loads(Path(path).read_text(encoding='utf-8-sig'))))
    return [i for i in found if i]


def read_chat_export(store, tenant_id):
    file = chat_export_file(store, tenant_id)
    if not file.is_file():
        return []
    # ponytail: whole export parsed once per file version; fine for thousands of chats.
    return [{**i, 'messages': [dict(m, id=uid()) for m in i['messages']]} for i in _chat_items(str(file), file.stat().st_mtime)]


def native_of(source, key, count):
    """The tool's own session behind an imported conversation. The next turn by the same tool resumes
    it natively, sending only the messages after `upto`; any other agent replays the transcript.
    A Claude Chat conversation has no local session to resume, so every agent replays it."""
    if source == 'claude_chat':
        return None
    return {'provider': PROVIDER_OF[source], 'id': key, 'upto': count}


def import_item(store, tenant_id, project, source, item):
    session = {'id': uid(), 'project_id': project['id'], 'name': item['name'] or 'Imported conversation', 'messages': item['messages'], 'commands': [],
               'created_at': item['created_at'], 'updated_at': item['messages'][-1]['created_at'], 'auto_named': False,
               'imported_key': f'{source}:{item["key"]}', 'imported_from': source, 'native': native_of(source, item['key'], len(item['messages']))}
    store.put(tenant_id, 'sessions', session)
    return session


def cli_conversations(store, tenant_id, project):
    """Recent Claude, Codex and OpenCode conversations about this folder, newest first, for the resume picker."""
    imported = {s['imported_key']: s['id'] for s in store.list(tenant_id, 'sessions') if s.get('imported_key') and s.get('project_id') == project['id']}
    own = own_sessions(store, tenant_id) - set(imported)
    rows = []
    found = [(source, item) for source, reader in READERS.items() for item in reader(project['root']) if f'{source}:{item["key"]}' not in own]
    found += [('claude_chat', item) for item in read_chat_export(store, tenant_id)]
    for source, item in found:
        first = next(m['content'] for m in item['messages'] if m['role'] == 'user')
        rows.append({'source': source, 'key': item['key'], 'name': item['name'], 'first': first[:300], 'created_at': item['created_at'],
                     'updated_at': item['messages'][-1]['created_at'], 'messages': len(item['messages']),
                     'session_id': imported.get(f'{source}:{item["key"]}')})
    return sorted(rows, key=lambda r: r['updated_at'], reverse=True)[:80]


def resume_cli(store, tenant_id, project, source, key):
    """One CLI conversation as a session here: imported now, or the one imported before."""
    if source == 'claude':  # Its file is named by the key: read that one, not every conversation.
        file = claude_folder(project['root'])/f'{key}.jsonl'
        item = claude_conversation(file) if Path(key).name == key and file.is_file() else None
    elif source == 'claude_chat':
        item = next((i for i in read_chat_export(store, tenant_id) if i['key'] == key), None)
    else:
        item = next((i for i in READERS[source](project['root']) if i['key'] == key), None)
    if item is None:
        raise LookupError(f'That {source.title()} conversation is no longer on this computer.')
    existing = next((s for s in store.list(tenant_id, 'sessions') if s.get('imported_key') == f'{source}:{key}' and s.get('project_id') == project['id']), None)
    if existing is None:
        return import_item(store, tenant_id, project, source, item)
    if existing.get('archived'):
        existing['archived'] = False
        store.put(tenant_id, 'sessions', existing)
    return existing



INSTALL = {
    'claude_cli': {'install': 'irm https://claude.ai/install.ps1 | iex', 'signin': 'claude', 'models': ['sonnet', 'opus', 'haiku', 'fable'], 'default': 'sonnet'},
    'codex_cli': {'install': 'npm install -g @openai/codex', 'signin': 'codex login', 'models': ['gpt-6.2-sol', 'gpt-6-astra', 'gpt-6-luna'], 'default': 'gpt-6.2-sol'},
    'opencode_cli': {'install': 'npm install -g @opencode/cli', 'signin': 'opencode auth login', 'models': [], 'default': ''},
    'gemini_cli': {'install': 'Install the Antigravity CLI from https://antigravity.google', 'signin': 'agy', 'models': [], 'default': ''},
    'deepseek_harness': {'install': 'Install DeepSeek Harness from https://github.com/deepseek-ai/deepseek-harness', 'signin': 'Configure the headless profile in DeepSeek Harness', 'models': ['headless'], 'default': 'headless'},
}


async def opencode_models():
    """The model identifiers this machine's OpenCode offers (`opencode models`), free ones first."""
    try:
        launch = resolve_cli('opencode_cli')
    except ProviderError:
        return []
    try:
        _, out, _ = await localprocess.run([*launch, 'models'], 40, stderr=asyncio.subprocess.DEVNULL)
    except TimeoutError:
        return []
    found = [line.strip() for line in out.decode('utf-8', 'replace').splitlines() if '/' in line.strip() and ' ' not in line.strip()]
    return sorted(found, key=lambda m: (not m.endswith('-free'), m))


async def gemini_models():
    """The model identifiers this machine's Antigravity CLI offers (`agy models`: an id, a tab, a label), and its default."""
    try:
        launch = resolve_cli('gemini_cli')
    except ProviderError:
        return [], None
    try:
        _, out, _ = await localprocess.run([*launch, 'models'], 40, stderr=asyncio.subprocess.DEVNULL)
    except TimeoutError:
        return [], None
    rows = [line.split('	', 1) for line in out.decode('utf-8', 'replace').splitlines() if '	' in line]
    labels = {label.strip(): ident.strip() for ident, label in rows}
    try:
        chosen = json.loads((Path.home()/'.gemini'/'antigravity-cli'/'settings.json').read_text(encoding='utf-8')).get('model')
    except (OSError, ValueError):
        chosen = None
    return [ident.strip() for ident, _ in rows], labels.get(chosen or '')


async def codex_models():
    """The identifiers this machine's Codex offers, and its configured default."""
    try:
        launch = resolve_cli('codex_cli')
    except ProviderError:
        return [], None
    proc = await asyncio.create_subprocess_exec(*launch, 'debug', 'models', env=child_env(), stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **child_flags())
    try:
        async with asyncio.timeout(25):
            out, _ = await proc.communicate()
        slugs = [m['slug'] for m in json.loads(out.decode('utf-8', 'replace')).get('models', []) if m.get('visibility', 'list') == 'list']
    except (TimeoutError, ValueError, KeyError):
        await terminate(proc)
        slugs = []
    default = None
    config = Path.home()/'.codex'/'config.toml'
    if config.is_file():
        found = re.search(r'^model\s*=\s*"([^"]+)"', config.read_text(encoding='utf-8', errors='replace'), re.M)
        default = found.group(1) if found else None
    return slugs, default


def claude_models(home=None):
    """Model ids the signed-in Claude account offers, from the catalog Claude Code caches (it holds extras like Mythos)."""
    home = Path(home or os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    try:
        # A token Frontier passes on (FRONTIER_PASS_ENV) signs the agents in instead, possibly to another
        # org; Claude Code caches that login's catalog under the token's hash, not the org.
        token = child_env().get('CLAUDE_CODE_OAUTH_TOKEN')
        if token:
            pattern = f'tok-{hashlib.sha256(token.encode()).hexdigest()[:12]}-cc.json'
        else:
            config = home/'.claude.json' if (home/'.claude.json').is_file() else home.parent/'.claude.json'
            pattern = json.loads(config.read_text(encoding='utf-8'))['oauthAccount']['organizationUuid'] + '-*-cc.json'
        newest = max((home/'cache'/'model-catalog').glob(pattern), key=lambda f: f.stat().st_mtime)
        return [m['id'] for m in json.loads(newest.read_text(encoding='utf-8'))['catalog']['config']['models']]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def opencode_default():
    for path in (Path.home()/'.config'/'opencode'/'opencode.json', Path.home()/'.config'/'opencode'/'opencode.jsonc'):
        if path.is_file():
            try:
                from .vscode_themes import jsonc
                model = jsonc(path.read_text(encoding='utf-8', errors='replace')).get('model')
                if isinstance(model, dict):  # OpenCode 2: {"providerID": ..., "model": ...}
                    model = f'{model.get("providerID")}/{model.get("model")}' if model.get('providerID') and model.get('model') else None
                return model
            except ValueError:
                return None
    return None


async def detect():
    """Each agent tool: whether it is installed, where, its version, and the identifiers to offer."""
    async def one(provider):
        info = dict(INSTALL[provider])
        row = {'provider': provider, 'label': CLI_TOOLS[provider][2], 'installed': False, 'path': None, 'version': None,
               'install': info['install'], 'signin': info['signin'], 'models': list(info['models']), 'default': info['default']}
        try:
            row['path'] = ' '.join(resolve_cli(provider))
            row['version'] = re.search(r'\d+\.\d+(\.\d+)?', await probe_cli(provider)).group(0)
            row['installed'] = True
        except (ProviderError, AttributeError, OSError):
            return row
        if provider == 'claude_cli':
            row['models'] += [m for m in claude_models() if m not in row['models']]
        if provider == 'codex_cli':
            slugs, default = await codex_models()
            if slugs:
                row['models'] = slugs
            row['default'] = default if default in row['models'] else (row['models'][0] if row['models'] else row['default'])
        if provider == 'gemini_cli':
            listed, default = await gemini_models()
            row['models'] = listed
            row['default'] = default or (listed[0] if listed else '')
        if provider == 'opencode_cli':
            listed = await opencode_models()
            configured = opencode_default()
            row['models'] = ([configured] if configured else []) + [m for m in listed if m != configured]
            row['default'] = configured or (row['models'][0] if row['models'] else '')
        return row
    return await asyncio.gather(*(one(p) for p in CLI_TOOLS))


# ── Subscription limits: how much of each plan's window is used, as the tools' own /usage shows ──

LIMITS_CACHE = {}  # provider -> (valid until, result). The endpoints rate-limit hard, so they are asked rarely.
LIMITS_TTL = 300


def fetch_json(url, headers):
    """GET a JSON document; a refusal carries the server's Retry-After when it sends one."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Frontier', **headers}), timeout=15) as response:
            return json.loads(response.read().decode('utf-8')), None, None
    except urllib.error.HTTPError as exc:
        wait = exc.headers.get('retry-after') if exc.headers else None
        wait = int(wait) if wait and wait.strip().isdigit() else None
        if exc.code == 429:
            return None, 'Usage figures are rate limited by the provider for a moment. Your allowance is not affected.', wait
        if exc.code in (401, 403):
            return None, 'The sign-in has expired. Run the tool once in a terminal to refresh it.', None
        return None, f'The provider answered HTTP {exc.code}.', wait
    except (OSError, ValueError) as exc:
        return None, f'Could not reach the provider: {exc}', None


def read_token(path, *keys):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        for key in keys:
            value = value[key]
        return value if isinstance(value, str) and value else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def claude_limits(home=None):
    import os
    home = Path(home or os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    token = read_token(home/'.credentials.json', 'claudeAiOauth', 'accessToken')
    if not token:
        return None  # Not signed in to Claude Code with a subscription on this computer.
    payload, error, wait = fetch_json('https://api.anthropic.com/api/oauth/usage', {'Authorization': f'Bearer {token}', 'anthropic-beta': 'oauth-2025-04-20'})
    if payload is None:
        return {'provider': 'claude_cli', 'label': 'Claude', 'plan': None, 'error': error, 'retry_after': wait, 'limits': []}
    names = {'session': 'Current session', 'weekly_all': 'Week, all models'}
    limits = []
    for entry in payload.get('limits') or []:
        if not isinstance(entry.get('percent'), (int, float)):
            continue
        label = names.get(entry.get('kind')) or ((entry.get('scope') or {}).get('model') or {}).get('display_name') or str(entry.get('kind') or 'Usage').replace('_', ' ').capitalize()
        limits.append({'label': label, 'percent': float(entry['percent']), 'severity': entry.get('severity') or 'normal', 'resets_at': entry.get('resets_at')})
    return {'provider': 'claude_cli', 'label': 'Claude', 'plan': None, 'error': None, 'retry_after': None, 'limits': limits}


def codex_limits(home=None):
    import os
    from datetime import datetime, timezone
    home = Path(home or os.environ.get('CODEX_HOME') or Path.home()/'.codex')
    token = read_token(home/'auth.json', 'tokens', 'access_token')
    if not token:
        return None
    payload, error, wait = fetch_json('https://chatgpt.com/backend-api/wham/usage', {'Authorization': f'Bearer {token}'})
    if payload is None:
        return {'provider': 'codex_cli', 'label': 'Codex', 'plan': None, 'error': error, 'retry_after': wait, 'limits': []}
    limits = []
    for key in ('primary_window', 'secondary_window'):
        window = (payload.get('rate_limit') or {}).get(key)
        if not window or not isinstance(window.get('used_percent'), (int, float)):
            continue
        seconds = window.get('limit_window_seconds') or 0
        label = {604800: 'Week', 18000: '5 hours'}.get(seconds) or (f'{seconds // 86400} days' if seconds and seconds % 86400 == 0 else f'{seconds // 3600} hours')
        reset = window.get('reset_at')
        limits.append({'label': label, 'percent': float(window['used_percent']), 'severity': 'normal',
                       'resets_at': datetime.fromtimestamp(reset, timezone.utc).isoformat() if isinstance(reset, (int, float)) else None})
    return {'provider': 'codex_cli', 'label': 'Codex', 'plan': payload.get('plan_type'), 'error': None, 'retry_after': None, 'limits': limits}


READERS_LIMITS = {'claude_cli': claude_limits, 'codex_cli': codex_limits}
DEFAULT_LOGINS = [{'provider': 'claude_cli', 'name': 'Default sign-in', 'home': None}, {'provider': 'codex_cli', 'name': 'Default sign-in', 'home': None}]


def one_login(login, force):
    """One login's windows, cached per login. A good answer is kept five minutes; a refusal until the
    provider's Retry-After, or a minute, so a refresh never hammers an endpoint that rate-limits."""
    import time
    key = (login['provider'], str(login['home']))
    until, result = LIMITS_CACHE.get(key, (0, None))
    if force and result is not None and not result['error']:
        until = 0  # A refresh re-asks a good answer, never one the provider asked us to wait on.
    if time.time() >= until:
        result = READERS_LIMITS[login['provider']](login['home'])
        ttl = LIMITS_TTL if result is None or not result['error'] else (result['retry_after'] or 60)
        LIMITS_CACHE[key] = (time.time() + ttl, result)
    return result


def pool(provider, label, logins):
    """Several logins for one tool as one allowance: each window is the average of the logins that have
    it, since each login brings its own full window; it resets when the first of them does."""
    good = [login for login in logins if not login['error']]
    windows = {}
    for login in good:
        for limit in login['limits']:
            windows.setdefault(limit['label'], []).append(limit)
    limits = []
    for name, found in windows.items():
        resets = sorted(entry['resets_at'] for entry in found if entry.get('resets_at'))
        rank = {'normal': 0, 'warning': 1, 'critical': 2}
        limits.append({'label': name, 'percent': round(sum(entry['percent'] for entry in found) / len(found), 1), 'logins': len(found),
                       'severity': max((entry.get('severity') or 'normal' for entry in found), key=lambda v: rank.get(v, 0)), 'resets_at': resets[0] if resets else None})
    plans = sorted({login['plan'] for login in good if login.get('plan')})
    error = None if good else (logins[0]['error'] if logins else None)
    return {'provider': provider, 'label': label, 'plan': ', '.join(plans) or None, 'error': error,
            'retry_after': None if good else logins[0].get('retry_after'), 'limits': limits, 'logins': logins}


def subscription_limits(force=False, logins=None):
    """Every signed-in subscription's usage windows, pooled per tool when there are several logins."""
    by_provider = {}
    for login in logins or DEFAULT_LOGINS:
        result = one_login(login, force)
        if result is not None:
            by_provider.setdefault(login['provider'], []).append({**result, 'name': login['name']})
    return [pool(provider, found[0]['label'], found) for provider, found in by_provider.items()]


# ── First run: folders the agent tools already have conversations about ──

def history_folders(limit=30):
    """Folders Claude Code and Codex hold conversations about, newest first, counting only conversations
    someone had (not ones started by `claude -p` or `codex exec`, which is how Frontier's own turns run).
    Only the head of each file is read, so this stays quick however long the histories are."""
    found = {}
    def note(cwd, source, stamp):
        if not cwd:
            return
        try:
            path = Path(cwd)
            if not path.is_dir():
                return
            key = str(path.resolve()).lower()
        except OSError:
            return
        row = found.setdefault(key, {'root': str(path.resolve()), 'claude': 0, 'codex': 0, 'last': 0})
        row[source] += 1
        row['last'] = max(row['last'], stamp)
    claude = Path.home()/'.claude'/'projects'
    for file in claude.glob('*/*.jsonl') if claude.is_dir() else []:
        try:
            with file.open(encoding='utf-8', errors='replace') as handle:
                for _, line in zip(range(40), handle):
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if record.get('type') == 'user' and record.get('cwd'):
                        if record.get('entrypoint') != 'sdk-cli':
                            note(record['cwd'], 'claude', file.stat().st_mtime)
                        break
        except OSError:
            continue
    codex = Path.home()/'.codex'/'sessions'
    for file in codex.rglob('*.jsonl') if codex.is_dir() else []:
        if (meta := codex_session(file)) is not None:
            note(meta.get('cwd'), 'codex', file.stat().st_mtime)
    import tempfile
    home, temp = str(Path.home().resolve()).lower(), str(Path(tempfile.gettempdir()).resolve()).lower()
    # A conversation started in the home folder, or in a throwaway temporary folder, is not a project.
    rows = [r for key, r in found.items() if key != home and not key.startswith(temp)]
    return sorted(rows, key=lambda r: r['last'], reverse=True)[:limit]
