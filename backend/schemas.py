"""Transport-independent contracts."""
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

Mode = Literal['read', 'edit', 'auto']

class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

# Agent command line tools take turns with their own files, shell and credentials.
# DeepSeek Harness may use an API-billed model inside its profile, unlike the subscription logins.
SUBSCRIPTION_PROVIDERS = ('claude_cli', 'codex_cli', 'opencode_cli', 'gemini_cli')
AGENT_PROVIDERS = (*SUBSCRIPTION_PROVIDERS, 'deepseek_harness')
# The reasoning efforts each tool takes from Frontier: Claude's --effort, Codex's model_reasoning_effort,
# OpenCode's --variant. Antigravity names its effort in the model ("…-high"); DeepSeek Harness takes none.
EFFORTS = {
    'claude_cli': ('low', 'medium', 'high', 'xhigh', 'max'),
    'codex_cli': ('low', 'medium', 'high', 'xhigh'),
    'opencode_cli': ('minimal', 'low', 'medium', 'high', 'xhigh', 'max'),
}
Effort = Literal['minimal', 'low', 'medium', 'high', 'xhigh', 'max']

def valid_effort(provider, effort):
    """The effort if this provider takes it, else None: a level a tool would refuse is never sent."""
    return effort if effort and effort in EFFORTS.get(provider, ()) else None

class ModelConfig(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    provider: Literal['anthropic', 'openai', 'custom_openai', 'ollama', 'claude_cli', 'codex_cli', 'opencode_cli', 'gemini_cli', 'deepseek_harness', 'typesafe']
    model_name: str = Field(min_length=1, max_length=150)
    api_key: str | None = Field(default=None, max_length=1000)
    base_url: str | None = None
    input_price: float | None = Field(default=None, ge=0)
    output_price: float | None = Field(default=None, ge=0)
    # Which signed-in subscription serves this agent. The name is a directory segment holding
    # that login's own credentials, so two subscriptions for the same provider can be connected
    # at once and a turn can move between them. Empty keeps the machine's own default sign-in.
    account: str | None = Field(default=None, max_length=40, pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
    # What this agent is good at, 0-10 per capability, for Adaptive routing. Empty means the
    # default profile for its provider and model family. This is the capability registry: a new
    # agent is a row plus, at most, these numbers, and the router never names a provider.
    capabilities: dict[str, int] | None = None
    cost_class: Literal['free', 'low', 'medium', 'high', 'premium'] | None = None
    # How hard this agent thinks by default; a message may choose another. Empty keeps the tool's own setting.
    effort: Effort | None = None
    # Codex only: Daybreak on or off for this agent's turns. Empty keeps the tool's own config.
    daybreak: bool | None = None
    enabled: bool = True

    @model_validator(mode='after')
    def endpoint(self):
        if self.provider in ('custom_openai', 'ollama') and not self.base_url:
            raise ValueError('A base URL is required for this provider.')
        if self.provider in AGENT_PROVIDERS:
            if self.api_key:
                raise ValueError('This agent uses credentials configured in its own command line tool, not a Frontier API key.')
            if self.base_url:
                raise ValueError('This agent has no endpoint to configure in Frontier.')
            if self.provider == 'deepseek_harness':
                if self.account:
                    raise ValueError('DeepSeek Harness uses its own configured profile, not a named Frontier login.')
                if self.model_name != 'headless':
                    raise ValueError('Use "headless"; DeepSeek Harness selects its model in that profile.')
            else:
                # These existing CLI rows represent subscription logins.
                self.input_price = self.output_price = 0.0
        elif self.account:
            raise ValueError('Only a subscription login has a named account.')
        if self.effort and not valid_effort(self.provider, self.effort):
            levels = EFFORTS.get(self.provider)
            raise ValueError(f'This agent takes {", ".join(levels)} as its effort.' if levels else
                             'This agent has no effort setting in Frontier.' + (' Name the effort in the model, such as gemini-3.8-flash-high.' if self.provider == 'gemini_cli' else ''))
        if self.daybreak is not None and self.provider != 'codex_cli':
            raise ValueError('Daybreak is a Codex setting.')
        if self.capabilities:
            from .adaptive import CAPABILITIES
            if any(k not in CAPABILITIES for k in self.capabilities) or any(not 0 <= v <= 10 for v in self.capabilities.values()):
                raise ValueError('Capabilities are ' + ', '.join(CAPABILITIES) + ', each 0 to 10.')
        if self.base_url:
            u = urlparse(self.base_url)
            if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.query or u.fragment:
                raise ValueError('Use an HTTP(S) endpoint without credentials, query, or fragment.')
            if self.provider in ('openai', 'anthropic', 'typesafe'):
                raise ValueError('Use OpenAI Compatible for a custom endpoint.')
        return self

class TenantInput(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    environment: str = Field(default='Development', max_length=50)
    # The small model Adaptive asks to classify a request, when one is set: any keyed OpenAI-
    # compatible or Anthropic model, a local Ollama model being the intended case. Empty means
    # deterministic heuristics only, which is the fallback whenever the classifier fails anyway.
    router_model_id: str | None = None
    # Rules every agent in this workspace is given at the top of every turn, and housekeeping.
    rules: str | None = Field(default=None, max_length=8000)
    auto_archive_days: int | None = Field(default=None, ge=1, le=365)
    memory_auto: bool = False
    worktree_cleanup_days: int | None = Field(default=None, ge=0, le=365)  # Remove archived sessions' worktrees after this many days.

class LoginInput(StrictModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=12, max_length=200)

class ProjectInput(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    root: str | None = Field(default=None, max_length=1000)

class CloneInput(StrictModel):
    url: str = Field(min_length=8, max_length=500)
    name: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode='after')
    def looks_like_a_repository(self):
        u = self.url.strip()
        if not (u.startswith(('https://', 'http://', 'ssh://', 'git@')) and not any(c in u for c in ' \n\r\t"\'')):
            raise ValueError('Give a repository URL such as https://github.com/owner/repo or git@github.com:owner/repo.git.')
        return self

class SessionInput(StrictModel):
    name: str = Field(default='New session', min_length=1, max_length=120)
    # A session can work on its own branch in a git worktree beside the project, so parallel
    # conversations never write over each other. The branch name is derived, never taken as is.
    worktree: bool = False
    branch: str | None = Field(default=None, max_length=120)

class GitPaths(StrictModel):
    paths: list[str] = Field(min_length=1, max_length=500)
    staged: bool = True

class CommitInput(StrictModel):
    message: str = Field(min_length=1, max_length=4000)

class SessionPatch(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    pinned: bool | None = None
    archived: bool | None = None
    snoozed_until: str | None = Field(default=None, max_length=40)  # ISO time; '' wakes it now.

class SlackListenInput(StrictModel):
    channel: str = Field(default='', max_length=100)  # A channel ID or #name, or a DM as @name or an ID; empty stops listening.
    anyone: bool = False  # Act on anyone's messages, not only the user's own.
    model_id: str = Field(default='adaptive', min_length=1)
    mode: Mode = 'edit'

class ContextChip(StrictModel):
    kind: Literal['file', 'terminal', 'diff', 'selection']
    path: str | None = Field(default=None, max_length=500)
    start: int | None = Field(default=None, ge=1)
    end: int | None = Field(default=None, ge=1)
    text: str | None = Field(default=None, max_length=20000)
    label: str | None = Field(default=None, max_length=200)

class SandboxSettings(StrictModel):
    files: bool = False
    network: Literal['open', 'agent', 'allowlist'] = 'open'
    allow: list[str] = Field(default_factory=list, max_length=100)

class ApprovalRule(StrictModel):
    tool: str = Field(min_length=1, max_length=200)
    prefix: str | None = Field(default=None, max_length=500)

class ProjectSettings(StrictModel):
    default_mode: Mode | None = None
    default_model_id: str | None = Field(default=None, max_length=80)
    worktree_setup: str | None = Field(default=None, max_length=500)
    worktree_copy: list[str] = Field(default_factory=list, max_length=20)
    protect_env: bool = True
    dev_command: str | None = Field(default=None, max_length=300)
    memory: str | None = Field(default=None, max_length=20000)
    turn_minutes: int | None = Field(default=None, ge=90, le=480)
    agent_browser: bool = False
    agent_browser_visible: bool = False
    agent_browser_mode: Literal['fresh', 'mine', 'full'] = 'fresh'
    agent_browser_channel: Literal['chrome', 'msedge', 'firefox'] = 'chrome'
    agent_browser_engine: Literal['playwright', 'agent-browser'] = 'playwright'
    agent_browser_token: str | None = Field(default=None, max_length=200)  # The Playwright extension's token; stored encrypted.
    sandbox: SandboxSettings | None = None
    team_adversary: bool = False
    check_adaptive: bool = False  # Adaptive runs the project's tests on each editing attempt; a newly failing suite re-plans or escalates.
    verified_delivery: bool = False  # Team work is reviewed by agent-stack and committed only on its GO.
    gate_approver: bool = False  # The independent gate's counting GO is the only success exit; the lead's done alone never commits.
    team_max_rounds: int = Field(default=8, ge=1, le=50)
    approval_rules: list[ApprovalRule] = Field(default_factory=list, max_length=200)  # Saved by Always allow; removed here.  # Cost guard on the team's review→fix→re-review loop.
    nc_channel: str | None = Field(default=None, max_length=40)  # Slack channel ID a gate_approver team's commit is handed to NC in.
    pinned: bool = False  # Kept at the top of the sidebar and the Projects dashboard.

class PrCreateInput(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default='', max_length=20000)
    base: str | None = Field(default=None, max_length=200)
    draft: bool = False
    reviewers: list[str] = Field(default_factory=list, max_length=20)
    labels: list[str] = Field(default_factory=list, max_length=30)

class PrReviewInput(StrictModel):
    event: Literal['approve', 'comment', 'request_changes']
    body: str = Field(default='', max_length=60000)

class PrEditInput(StrictModel):
    add_reviewers: list[str] = Field(default_factory=list, max_length=20)
    remove_reviewers: list[str] = Field(default_factory=list, max_length=20)
    add_labels: list[str] = Field(default_factory=list, max_length=30)
    remove_labels: list[str] = Field(default_factory=list, max_length=30)
    base: str | None = Field(default=None, max_length=200)

class PrMergeInput(StrictModel):
    method: Literal['squash', 'merge', 'rebase'] = 'squash'
    auto: bool = False
    delete_branch: bool = False
    disable_auto: bool = False

class DevServerInput(StrictModel):
    action: Literal['start', 'stop', 'restart', 'kill_port']
    command: str | None = Field(default=None, max_length=300)
    port: int | None = Field(default=None, ge=1, le=65535)

class RewindInput(StrictModel):
    restore_files: bool = True

class CatchupInput(StrictModel):
    since: str = Field(min_length=10, max_length=40)
    summarize: bool = False

class ImportInput(StrictModel):
    sources: list[Literal['claude', 'codex', 'opencode']] = Field(default_factory=lambda: ['claude', 'codex', 'opencode'], min_length=1)

class HistoryImportInput(StrictModel):
    roots: list[str] = Field(min_length=1, max_length=50)

class ResumeCliInput(StrictModel):
    source: Literal['claude', 'codex', 'opencode', 'claude_chat']
    key: str = Field(min_length=1, max_length=200)

class InstructionInput(StrictModel):
    content: str = Field(min_length=2, max_length=40000)
    model_id: str = Field(min_length=1)
    mode: Mode = 'edit'
    # This message's reasoning effort, over the agent's default; empty keeps the default.
    effort: Effort | None = None
    # Attachments named here are written into the project before the turn so the agent can read them.
    attachment_ids: list[str] = Field(default_factory=list, max_length=100)
    # While a turn is running: queue waits for it to finish; steer stops it and sends this instead.
    queue: bool = False
    steer: bool = False
    # Team mode: the chosen agent leads, plans the work, and other agents carry it out.
    team: bool = False
    # Typed references from the panels, rendered into the prompt beside the message.
    context: list[ContextChip] = Field(default_factory=list, max_length=20)

class CommandInput(StrictModel):
    command: str = Field(min_length=1, max_length=300)

class McpServerInput(StrictModel):
    name: str = Field(min_length=1, max_length=60, pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
    transport: Literal['stdio', 'http'] = 'stdio'
    command: str | None = Field(default=None, max_length=500)
    args: list[str] = Field(default_factory=list, max_length=40)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = Field(default=None, max_length=500)
    enabled: bool = True

    @model_validator(mode='after')
    def complete(self):
        if self.transport == 'http' and not (self.url or '').startswith(('http://', 'https://')):
            raise ValueError('An HTTP server needs a URL starting with http:// or https://.')
        if self.transport == 'stdio' and not self.command:
            raise ValueError('A stdio server needs a command.')
        return self

class ApprovalDecision(StrictModel):
    allow: bool
    always: bool = False  # Also save a project rule, so the same kind of request goes through unasked.
    message: str | None = Field(default=None, max_length=4000)  # A reason for a no, or the answer to a question.

class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    tool_name: str = Field(default='tool', max_length=200)
    input: dict = Field(default_factory=dict)
    tool_use_id: str | None = None
    kind: Literal['permission', 'question'] = 'permission'

class BoardTaskInput(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    notes: str = Field(default='', max_length=4000)
    status: Literal['todo', 'doing', 'blocked', 'done'] = 'todo'

class BoardTaskPatch(StrictModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)
    status: Literal['todo', 'doing', 'blocked', 'done'] | None = None

class SessionMessageInput(StrictModel):
    content: str = Field(min_length=1, max_length=50000)

class SlackReplyInput(StrictModel):
    thread_ts: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=39000)

class FanoutInput(StrictModel):
    content: str = Field(min_length=2, max_length=40000)
    model_ids: list[str] = Field(min_length=1, max_length=8)
    mode: Mode = 'edit'

class ReconcileInput(StrictModel):
    model_id: str = Field(min_length=1)
    mode: Mode = 'edit'

class AutomationInput(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    project_id: str = Field(min_length=1)
    prompt: str = Field(min_length=2, max_length=40000)
    model_id: str = Field(min_length=1)
    mode: Mode = 'edit'
    every: int | None = Field(default=None, ge=1, le=10080)
    daily_at: str | None = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    enabled: bool = True

    @model_validator(mode='after')
    def one_schedule(self):
        if self.every and self.daily_at:
            raise ValueError('Choose every N minutes or a daily time, not both.')
        return self

class RemoteInput(StrictModel):
    enabled: bool

class EnvironmentInput(StrictModel):
    name: str = Field(default='', max_length=80)
    link: str = Field(min_length=10, max_length=500)

class PushInput(StrictModel):
    enabled: bool | None = None
    server: str | None = Field(default=None, pattern=r'^https?://[^\s]+$', max_length=300)
    events: list[Literal['done', 'failed', 'waiting']] | None = None
    details: bool | None = None
    new_topic: bool = False

class PasswordInput(StrictModel):
    password: str = Field(min_length=12, max_length=200)

class FileWrite(BaseModel):
    model_config = ConfigDict(extra='forbid')  # File content keeps its whitespace, trailing newline included.
    content: str = Field(max_length=300000)
