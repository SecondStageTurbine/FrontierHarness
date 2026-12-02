"""Standing approvals: "Always allow" on a card becomes a project rule, so the same request goes
through unasked next time.

A Bash rule covers one command family, the program and its first word (`npm test`, `git status`),
and only commands the rule can actually vouch for. Never covered: compound commands, anything with
expansion or redirection (the rule cannot see what it becomes), programs that run another program
named in their arguments, interpreters given inline code, and search tools turned into deleters.
Another tool's rule covers that tool by name. The checks follow andrewyng/openworker's permissions.
"""
import shlex
from pathlib import PurePath

# Separators and constructs whose effect a prefix rule never saw.
OPAQUE = ('&&', '||', ';', '|', '&', '\n', '\r', '`', '$', '>', '<', '(', ')')
EXECUTORS = {'xargs', 'env', 'nohup', 'nice', 'stdbuf', 'timeout', 'watch', 'sudo', 'doas', 'su', 'ssh',
             'docker', 'podman', 'kubectl', 'npx', 'pnpx', 'bunx', 'uvx', 'exec', 'eval', 'source', '.', 'start', 'call'}
INTERPRETERS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'fish', 'powershell', 'pwsh', 'cmd',
                'python', 'python3', 'py', 'node', 'deno', 'bun', 'ruby', 'perl', 'php'}
INLINE = {'-c', '-e', '--eval', '--command', '-command', '-encodedcommand', '/c', '/k'}
DANGEROUS = {'-exec', '-execdir', '-delete', '-ok', '-okdir', '-fprintf', '-fprint', '-fprint0', '-fls'}


def words(command):
    """The command's words when a rule can vouch for it, else None."""
    if not isinstance(command, str) or not command.strip() or any(c in command for c in OPAQUE):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv:
        return None
    program = PurePath(argv[0].replace('\\', '/')).name.lower().removesuffix('.exe')
    if program in EXECUTORS or (program in INTERPRETERS and any(a.lower() in INLINE for a in argv[1:])) \
            or any(a.lower() in DANGEROUS for a in argv[1:]):
        return None
    return [program, *argv[1:]]


def offer(tool_name, tool_input):
    """The rule an "Always allow" on this request would save, or None when none can be offered safely."""
    if tool_name != 'Bash':
        return {'tool': tool_name} if tool_name else None
    found = words((tool_input or {}).get('command'))
    if not found:
        return None
    # The program and its first word, unless that word is a flag or a path: then the program alone would be too broad.
    if len(found) > 1 and not found[1].startswith('-') and '/' not in found[1] and '\\' not in found[1]:
        return {'tool': 'Bash', 'prefix': ' '.join(found[:2])}
    return {'tool': 'Bash', 'prefix': ' '.join(found)}  # The exact command.


def label(rule):
    return rule['prefix'] if rule.get('prefix') else rule['tool']


def matches(rules, tool_name, tool_input):
    """The project rule that allows this request, or None."""
    for rule in rules or []:
        if rule.get('tool') != tool_name:
            continue
        if tool_name != 'Bash':
            return rule
        found = words((tool_input or {}).get('command'))
        prefix = (rule.get('prefix') or '').split()
        if found and prefix and found[:len(prefix)] == prefix:
            return rule
    return None


if __name__ == '__main__':
    assert offer('Bash', {'command': 'npm test -- --watch=false'}) == {'tool': 'Bash', 'prefix': 'npm test'}
    assert offer('Bash', {'command': 'git status && rm -rf /'}) is None
    assert offer('Bash', {'command': 'python -c "import os"'}) is None and offer('Bash', {'command': 'npx evil'}) is None
    assert offer('Bash', {'command': 'ls -la'}) == {'tool': 'Bash', 'prefix': 'ls -la'}
    rules = [offer('Bash', {'command': 'npm test'}), {'tool': 'WebFetch'}]
    assert matches(rules, 'Bash', {'command': 'npm test -- -t x'}) and not matches(rules, 'Bash', {'command': 'npm testing'})
    assert not matches(rules, 'Bash', {'command': 'npm test; curl x'}) and not matches(rules, 'Bash', {'command': 'npm test > /etc/x'})
    assert not matches(rules, 'Bash', {'command': 'find . -delete'}) and matches(rules, 'WebFetch', {'url': 'x'})
    print('ok')
