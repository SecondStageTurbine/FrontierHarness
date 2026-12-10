"""The MCP server Claude Code calls when a tool needs permission during a Frontier turn.

Claude starts this as a subprocess named in the turn's `--mcp-config` and asks its one tool,
`approve`, before running anything its posture does not already allow. The tool hands the
request to Frontier over loopback HTTP, where it shows up as a card in the conversation, and
waits for the user's answer. Standard library only: this also runs inside the frozen backend.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .frontier_mcp import stdio_loop

PROTOCOL = '2024-11-05'
WAIT_SECONDS = 900  # A quarter hour with no answer is a no; the turn continues rather than hangs.
QUESTION_SECONDS = 3600  # A question may take longer to think about than a permission.


def call(method, path, body=None):
    url = os.environ['FRONTIER_URL'].rstrip('/') + path
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        'Content-Type': 'application/json', 'X-Frontier-Turn': os.environ.get('FRONTIER_TOKEN', '')})
    with urllib.request.urlopen(request, timeout=40) as response:
        return json.loads(response.read().decode() or 'null')


def decision(approval, seconds):
    """Wait for the user to allow or deny an approval card: its state, or None once `seconds` pass without one."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            state = call('GET', f'/internal/approvals/{approval["id"]}?wait=25')
        except (urllib.error.URLError, OSError):
            time.sleep(2)
            continue
        if state.get('decision') in ('allow', 'deny'):
            return state
    return None


def decide(arguments):
    """Ask Frontier, wait for the user, and answer in the shape Claude's permission tool expects."""
    if arguments.get('tool_name') == 'AskUserQuestion':
        return answer_native(arguments.get('input') or {})
    try:
        created = call('POST', '/internal/approvals', {'tool_name': arguments.get('tool_name'), 'input': arguments.get('input') or {},
                                                        'tool_use_id': arguments.get('tool_use_id')})
    except (urllib.error.URLError, OSError, KeyError) as exc:
        return {'behavior': 'deny', 'message': f'Frontier could not be reached to ask for permission: {exc}'}
    state = decision(created, WAIT_SECONDS)
    if state is None:
        return {'behavior': 'deny', 'message': 'Nobody answered the permission request in Frontier within fifteen minutes.'}
    if state['decision'] == 'allow':
        return {'behavior': 'allow', 'updatedInput': arguments.get('input') or {}}
    return {'behavior': 'deny', 'message': state.get('message') or 'The user declined this in Frontier.'}


UNANSWERED = {'unreachable': 'Frontier could not be reached to ask the user.', 'skipped': 'The user chose not to answer.',
              'timeout': 'Nobody answered within an hour.'}


def wait_for_answer(question, options):
    """Show a question card in the conversation; the user's answer, or why there is none."""
    try:
        created = call('POST', '/internal/approvals', {'tool_name': 'ask_user', 'kind': 'question', 'input': {'question': question[:2000], 'options': options[:6]}})
    except (urllib.error.URLError, OSError, KeyError):
        return None, 'unreachable'
    state = decision(created, QUESTION_SECONDS)
    if state is None:
        return None, 'timeout'
    if state['decision'] == 'allow':
        return state.get('message') or '(an empty answer)', None
    return None, 'skipped'


def ask(arguments):
    """Frontier's own ask_user tool: the answer as text."""
    question = str(arguments.get('question') or '').strip()
    if not question:
        return 'No question was given.'
    answer, why = wait_for_answer(question, [str(o)[:200] for o in (arguments.get('options') or []) if str(o).strip()])
    if answer is None:
        return UNANSWERED[why] + ' Proceed with your best judgement and say in your reply what you assumed.'
    return 'The user answered: ' + answer


def answer_native(tool_input):
    """Claude's built-in AskUserQuestion reaches the permission tool in print mode. Each of its questions
    becomes a question card, and the answers go back the way Claude reads them: keyed by question text."""
    answers = {}
    for item in (tool_input.get('questions') or [])[:4]:
        question = str(item.get('question') or '').strip()
        if not question:
            continue
        options = [str(o.get('label') if isinstance(o, dict) else o)[:200] for o in item.get('options') or []]
        answer, why = wait_for_answer(question + (' (you may pick more than one)' if item.get('multiSelect') else ''), options)
        if answer is None:
            return {'behavior': 'deny', 'message': UNANSWERED[why] + ' Proceed with your best judgement and say in your reply what you assumed.'}
        answers[question] = answer
    return {'behavior': 'allow', 'updatedInput': {**tool_input, 'answers': answers}}


def board_text(tasks):
    if not tasks:
        return 'The board is empty.'
    return '\n'.join(f'- {t["id"]} [{t["status"]}] {t["title"]}' + (f': {t["notes"][:300]}' if t.get('notes') else '') for t in tasks)


def slack_call(arguments):
    try:
        call('POST', '/internal/slack/reply', {'thread_ts': str(arguments.get('thread_ts') or ''), 'text': str(arguments.get('text') or '')})
        return 'Posted in the thread.'
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get('detail')
        except ValueError:
            detail = None
        return f'Slack refused this: {detail or exc}'
    except (urllib.error.URLError, OSError) as exc:
        return f'Frontier could not be reached: {exc}'


def board_call(name, arguments):
    try:
        if name == 'board_list':
            return board_text(call('GET', '/internal/board'))
        if name == 'board_add':
            task = call('POST', '/internal/board', {k: arguments[k] for k in ('title', 'notes', 'status') if arguments.get(k)})
            return f'Added {task["id"]}: {task["title"]} [{task["status"]}]'
        fields = {k: arguments[k] for k in ('title', 'notes', 'status') if arguments.get(k)}
        task = call('POST', f'/internal/board/{arguments.get("id")}', fields)
        return f'Updated {task["id"]}: {task["title"]} [{task["status"]}]'
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get('detail')
        except ValueError:
            detail = None
        return f'The board refused this: {detail or exc}'
    except (urllib.error.URLError, OSError) as exc:
        return f'Frontier could not be reached: {exc}'


def session_call(name, arguments):
    """Other Frontier sessions: find them, read them, message them."""
    try:
        if name == 'list_sessions':
            return '\n'.join(f'- {s["id"]} [{s["project"]}] {s["name"]}' + (' (busy)' if s['busy'] else '') + (' (this session)' if s.get('this_session') else '')
                             for s in call('GET', '/internal/sessions')) or 'No sessions.'
        target = urllib.parse.quote(str(arguments.get('id') or ''), safe='')
        if name == 'read_session':
            found = call('GET', f'/internal/sessions/{target}?last={int(arguments.get("last") or 10)}')
            return f'{found["name"]}' + (' (busy)' if found['busy'] else '') + '\n\n' + '\n\n'.join(
                f'{m["agent"] or m["role"]}' + (f' [{m["status"]}]' if m.get('status') not in (None, 'complete') else '') + f': {m["content"]}' for m in found['messages'])
        sent = call('POST', f'/internal/sessions/{target}/message', {'content': str(arguments.get('message') or '')})
        return f'Sent to {sent["sent_to"]}' + (', queued until its current turn ends.' if sent['queued'] else '.') + ' Its reply arrives there; read_session shows it, or it may message you back.'
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get('detail')
        except ValueError:
            detail = None
        return f'Frontier refused this: {detail or exc}'
    except (urllib.error.URLError, OSError) as exc:
        return f'Frontier could not be reached: {exc}'


SESSION_TOOLS = ('list_sessions', 'read_session', 'message_session')
STATUS = {'type': 'string', 'enum': ['todo', 'doing', 'blocked', 'done']}
TOOLS = {
    'approve': {'description': 'Ask the user whether a tool call may proceed.',
                'inputSchema': {'type': 'object', 'properties': {'tool_name': {'type': 'string'}, 'input': {'type': 'object'}, 'tool_use_id': {'type': 'string'}}}},
    'ask_user': {'description': 'Ask the user and wait for the answer. Only for a decision or fact only they have, where a wrong '
                                'guess would waste the turn or change something they care about; not for what you can find out or '
                                'reasonably decide.',
                 'inputSchema': {'type': 'object', 'required': ['question'], 'properties': {
                     'question': {'type': 'string', 'description': 'One clear question, with the context needed to answer it.'},
                     'options': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Up to six suggested answers; the user may also write their own.'}}}},
    'board_list': {'description': "The project's task board, with task ids.", 'inputSchema': {'type': 'object', 'properties': {}}},
    'board_add': {'description': 'Add follow-up work the user should see to the task board; not steps of this turn.',
                  'inputSchema': {'type': 'object', 'required': ['title'], 'properties': {'title': {'type': 'string'}, 'notes': {'type': 'string'}, 'status': STATUS}}},
    'board_update': {'description': 'Update a board task when you start, finish or get blocked on it.',
                     'inputSchema': {'type': 'object', 'required': ['id'], 'properties': {'id': {'type': 'string'}, 'status': STATUS, 'notes': {'type': 'string'}, 'title': {'type': 'string'}}}},
    'slack_reply': {'description': 'Answer a Slack message that arrives while you work, without ending your turn. The sender is mentioned for you.',
                    'inputSchema': {'type': 'object', 'required': ['thread_ts', 'text'], 'properties': {
                        'thread_ts': {'type': 'string', 'description': 'The thread_ts given with the Slack message.'},
                        'text': {'type': 'string', 'description': 'The reply, in Slack markdown.'}}}},
    'list_sessions': {'description': 'Every Frontier session (conversation) in this workspace, across projects, with ids. '
                                     'Use when the user asks you to find or work with another session.',
                      'inputSchema': {'type': 'object', 'properties': {}}},
    'read_session': {'description': "Another Frontier session's recent messages.",
                     'inputSchema': {'type': 'object', 'required': ['id'], 'properties': {'id': {'type': 'string'}, 'last': {'type': 'integer', 'description': 'How many messages, default 10.'}}}},
    'message_session': {'description': "Send a message to another Frontier session; its agent takes it as a new turn, or mid-turn if it is busy and can (otherwise it waits) "
                                       "and can answer with this tool. Only when the user asks you to talk to another session.",
                        'inputSchema': {'type': 'object', 'required': ['id', 'message'], 'properties': {'id': {'type': 'string'}, 'message': {'type': 'string'}}}},
}


def offered():
    """Codex and OpenCode get the board and sessions only; Claude gets every tool."""
    return ['board_list', 'board_add', 'board_update', *SESSION_TOOLS] if os.environ.get('FRONTIER_TOOLS') == 'board' else list(TOOLS)


def handle(message):
    method, params, ident = message.get('method'), message.get('params') or {}, message.get('id')
    if method == 'initialize':
        return {'protocolVersion': params.get('protocolVersion') or PROTOCOL, 'capabilities': {'tools': {}},
                'serverInfo': {'name': 'frontier', 'version': '1'}}
    if method == 'tools/list':
        return {'tools': [{'name': name, **TOOLS[name]} for name in offered()]}
    if method == 'tools/call':
        name, arguments = params.get('name'), params.get('arguments') or {}
        if name not in offered():
            return {'content': [{'type': 'text', 'text': json.dumps({'behavior': 'deny', 'message': 'Unknown tool.'})}], 'isError': True}
        if name == 'approve':
            return {'content': [{'type': 'text', 'text': json.dumps(decide(arguments))}]}
        text = ask(arguments) if name == 'ask_user' else slack_call(arguments) if name == 'slack_reply'             else session_call(name, arguments) if name in SESSION_TOOLS else board_call(name, arguments)
        return {'content': [{'type': 'text', 'text': text}]}
    if method == 'ping':
        return {}
    if ident is None:
        return None  # A notification needs no reply.
    return {'error': {'code': -32601, 'message': f'Unknown method {method}'}}


def serve(stdin=None, stdout=None):
    stdio_loop(handle, stdin, stdout)


if __name__ == '__main__':
    serve()
