import {test,expect} from '@playwright/test';

test('one conversation, any agent: selection, switching, team mode, rewind, snooze, project settings',async({page})=>{
 const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('favicon'))errors.push('console: '+m.text())});
 const request=page.request;
 await request.post('/api/auth/setup',{data:{username:'desktop-tester',password:'desktop-test-password-2026'}});
 const t=(await (await request.post('/api/tenants',{data:{name:'Desktop test workspace'}})).json()).id;
 // Two agents to switch between, and one API-key model that must never be offered as an agent.
 await request.post(`/api/t/${t}/models`,{data:{name:'Claude',provider:'claude_cli',model_name:'sonnet'}});
 await request.post(`/api/t/${t}/models`,{data:{name:'Codex',provider:'codex_cli',model_name:'gpt-5.6-sol'}});
 await request.post(`/api/t/${t}/models`,{data:{name:'Keyed',provider:'custom_openai',model_name:'test-model',base_url:'http://127.0.0.1:9999/v1',api_key:'k'}});

 await page.goto('/');
 await page.getByRole('button',{name:'Create your first project',exact:true}).click();
 await expect(page.getByLabel('Or clone a repository',{exact:true})).toBeVisible();
 await page.getByLabel('Project name',{exact:true}).fill('Authentication project');
 await page.getByRole('button',{name:'Create project',exact:true}).click();
 await expect(page.getByRole('heading',{name:'What are we working on?'})).toBeVisible();

 // The agent selector offers agents only: an API key reaches a model, not an agent. Adaptive is the default.
 const agent=page.getByLabel('Agent',{exact:true});
 await expect(agent).toBeVisible();
 expect(await agent.locator('option').allTextContents()).toEqual(['Adaptive','Claude','Codex']);
 expect(await agent.locator('optgroup').allInnerTexts()).toHaveLength(2);
 await expect(agent).toHaveValue('adaptive');
 await expect(page.locator('.composer-footnote')).toContainText('least expensive agent');

 // What the agent may do is chosen per turn and defaults to Full auto.
 const mode=page.getByLabel('What the agent may do',{exact:true});
 await expect(mode).toHaveValue('auto');
 await agent.selectOption({label:'Claude'});
 await mode.selectOption('read');
 await expect(page.locator('.composer-footnote')).toContainText('cannot change anything');
 await mode.selectOption('edit');

 // Team mode: Adaptive cannot lead; a chosen agent can, and the footnote says what it will do.
 const team=page.getByRole('button',{name:'Toggle team mode',exact:true});
 await agent.selectOption('adaptive');
 await team.click();
 await expect(page.locator('.composer-error')).toContainText('Adaptive cannot lead');
 await page.getByRole('button',{name:'Dismiss error',exact:true}).click();
 await agent.selectOption({label:'Claude'});
 await team.click();
 await expect(team).toHaveAttribute('aria-pressed','true');
 await expect(team).toHaveClass(/on/);
 await expect(page.locator('.team-strip')).toContainText('Claude leads');
 await expect(page.locator('.composer.team')).toBeVisible();
 await expect(page.locator('.composer-footnote')).toContainText('Claude will lead');
 await team.click();
 await expect(team).toHaveAttribute('aria-pressed','false');

 // The composer draft survives a reload, and the conversation is empty until a turn is sent.
 await page.getByLabel('Ask Frontier',{exact:true}).fill('Explain this project.');
 await page.reload();
 await expect(page.getByLabel('Ask Frontier',{exact:true})).toHaveValue('Explain this project.');
 await expect(page.getByRole('heading',{name:'What are we working on?'})).toBeVisible();

 // One turn with the scripted agent, then Edit from here rewinds the conversation into the composer.
 await page.getByLabel('Agent',{exact:true}).selectOption({label:'Claude'});
 await page.getByRole('button',{name:'Send',exact:true}).click();
 await expect(page.locator('.agent-turn')).toContainText('Done.',{timeout:15000});
 await page.locator('.user-message').hover();
 await page.getByRole('button',{name:'Edit from here',exact:true}).click();
 await page.getByRole('button',{name:'Confirm',exact:true}).click();
 await expect(page.getByLabel('Ask Frontier',{exact:true})).toHaveValue('Explain this project.');
 await expect(page.getByRole('heading',{name:'What are we working on?'})).toBeVisible();

 // Another turn, then the session menu: snooze hides the session under its own list.
 await page.getByRole('button',{name:'Send',exact:true}).click();
 await expect(page.locator('.agent-turn')).toContainText('Done.',{timeout:15000});
 // A manual agent choice belongs to this conversation. Another conversation may choose another
 // agent, and returning here (including after a reload) restores Claude rather than Adaptive.
 await page.locator('.new-session-button').click();
 await agent.selectOption({label:'Codex'});
 await page.getByLabel('Ask Frontier',{exact:true}).fill('Use Codex in this conversation.');
 await page.getByRole('button',{name:'Send',exact:true}).click();
 await expect(page.locator('.agent-turn')).toContainText('Done.',{timeout:15000});
 await page.locator('.session-list>button',{hasText:'Explain this project.'}).click();
 await expect(agent.locator('option:checked')).toHaveText('Claude');
 await page.reload();
 await expect(agent.locator('option:checked')).toHaveText('Claude');
 await page.locator('.session-list>button',{hasText:'Use Codex in this conversation.'}).click();
 await expect(agent.locator('option:checked')).toHaveText('Codex');
 await page.locator('.session-list>button',{hasText:'Explain this project.'}).click();
 // Selecting text in a reply offers to cite it, and the citation becomes a chip under the composer.
 await page.locator('.agent-turn .inline-build').first().evaluate(el=>{const r=document.createRange();r.selectNodeContents(el);const s=window.getSelection()!;s.removeAllRanges();s.addRange(r)});
 await page.locator('.conversation-thread').dispatchEvent('mouseup');
 await page.getByRole('button',{name:'Cite in composer',exact:true}).click();
 await expect(page.locator('.context-chips')).toContainText('reply from Claude');
 await page.locator('.context-chips button').first().click();
 const row=page.locator('.session-list>button').first();
 await row.click({button:'right'});
 const menu=page.getByRole('menu');
 await expect(menu.getByRole('menuitem',{name:'Remember this session'})).toBeVisible();
 await menu.getByRole('menuitem',{name:'Snooze 1 hour'}).click();
 await expect(page.locator('.archived-toggle',{hasText:'Snoozed (1)'})).toBeVisible();
 await page.locator('.archived-toggle',{hasText:'Snoozed (1)'}).click();
 await expect(page.locator('.session-list>button').first()).toBeVisible();

 // The preview panel offers the agent a browser, saved on the project without disturbing its other settings.
 await page.getByRole('button',{name:'Open preview',exact:true}).click();
 await page.locator('.agent-browser input[type=checkbox]').first().check();
 await expect(page.locator('.agent-browser')).toContainText('screenshots appear here');
 await page.keyboard.press('Escape');
 // Subscription usage sits in the gutter beside the composer on a wide window, and hides on a narrow one.
 await page.setViewportSize({width:1900,height:1000});
 await expect(page.locator('.usage-dock')).toContainText('Week, all models');
 await expect(page.locator('.usage-dock')).toContainText('Codex');
 await page.screenshot({path:'test-results/usage-dock.png'});
 await page.setViewportSize({width:1100,height:1000});
 await expect(page.locator('.usage-dock')).toBeHidden();
 await page.setViewportSize({width:1440,height:1000});
 // The same figures are in Settings → Usage for any window width.
 await page.getByRole('button',{name:'Settings',exact:true}).click();
 await page.locator('.desktop-settings nav button',{hasText:'Usage'}).click();
 await expect(page.locator('.usage-dock.inline')).toContainText('Subscription limits');
 await expect(page.locator('.usage-dock.inline')).toContainText('Week, all models');
 await expect(page.locator('.usage-dock.inline')).toContainText('2 logins pooled');
 await expect(page.locator('.usage-dock.inline')).toContainText('24% of the combined allowance left');
 await expect(page.locator('.usage-dock.inline .usage-logins')).toContainText('work');
 await page.screenshot({path:'test-results/usage-settings.png'});
 await page.keyboard.press('Escape');
 // Resume from CLI: the sidebar button and /resume open the same picker of Claude and Codex conversations.
 await page.getByRole('button',{name:'Resume from CLI',exact:true}).click();
 await expect(page.getByRole('dialog')).toContainText('Resume from CLI');
 await expect(page.getByRole('dialog').locator('.resume-list, p.muted').first()).toBeVisible({timeout:30000});
 await page.keyboard.press('Escape');
 await page.getByPlaceholder(/Ask|Message|Tell/).first().fill('/res');
 await expect(page.locator('.slash-menu')).toContainText('/resume');
 await page.getByPlaceholder(/Ask|Message|Tell/).first().fill('/go');
 await expect(page.locator('.slash-menu')).toContainText('/goal');
 await expect(page.locator('.slash-menu')).toContainText('Frontier');
 await page.screenshot({path:'test-results/slash-menu.png'});
 // /goal works with any agent: the scripted one never reports on the goal, so it pauses after two turns.
 await page.getByPlaceholder(/Ask|Message|Tell/).first().fill('/goal Tidy the README');
 await page.getByPlaceholder(/Ask|Message|Tell/).first().press('Enter');
 await expect(page.locator('.goal-strip')).toContainText('Tidy the README');
 await expect(page.locator('.goal-strip')).toContainText('paused',{timeout:20000});
 await page.locator('.goal-strip').screenshot({path:'test-results/goal-strip.png'});
 await page.getByRole('button',{name:'Clear goal'}).click();
 await expect(page.locator('.goal-strip')).toHaveCount(0);
 await page.getByPlaceholder(/Ask|Message|Tell/).first().fill('');
 // Project settings from the project's own menu: memory saved and read back.
 await page.locator('.project-list .project-main').first().click({button:'right'});
 await page.getByRole('menuitem',{name:'Project settings…'}).click();
 await page.getByLabel('Notes every agent is given',{exact:true}).fill('- Uses tabs.');
 await page.locator('.toggle-row',{hasText:'Verified delivery'}).getByRole('switch').check();
 await page.getByRole('button',{name:'Save settings',exact:true}).click();
 await expect(page.locator('.toast')).toContainText('Project settings saved');
 await page.locator('.project-list .project-main').first().click({button:'right'});
 await page.getByRole('menuitem',{name:'Project settings…'}).click();
 await expect(page.getByLabel('Notes every agent is given',{exact:true})).toHaveValue('- Uses tabs.');
 await expect(page.locator('.toggle-row',{hasText:'Verified delivery'}).getByRole('switch')).toBeChecked();
 await page.keyboard.press('Escape');

 // Settings: every page is there, the workspace rules save, and the tools table renders.
 await page.getByRole('button',{name:'Settings',exact:true}).click();
 expect(await page.locator('.modal.wide').evaluate(el=>el.clientWidth)).toBeGreaterThan(1100);  // Settings use the window, not a 800px dialog.
 // Either edge of a wide dialog drags it wider or narrower, and the width is remembered.
 const before=await page.locator('.modal.wide').evaluate(el=>el.getBoundingClientRect().width);
 const grip=await page.locator('.modal-resizer.right').boundingBox();
 await page.mouse.move(grip!.x+grip!.width/2,grip!.y+200);await page.mouse.down();await page.mouse.move(grip!.x-120,grip!.y+200,{steps:6});await page.mouse.up();
 const after=await page.locator('.modal.wide').evaluate(el=>el.getBoundingClientRect().width);
 expect(before-after).toBeGreaterThan(150);
 await page.keyboard.press('Escape');
 await page.getByRole('button',{name:'Settings',exact:true}).click();
 expect(Math.abs(await page.locator('.modal.wide').evaluate(el=>el.getBoundingClientRect().width)-after)).toBeLessThan(3);
 const tabs=await page.locator('.desktop-settings nav button').allTextContents();
 expect(tabs).toEqual(['General','Agents & Providers','MCP & Skills','Automations','Usage','Remote access','Environments','Workspaces','Security','Developer']);
 await page.getByLabel('Rules for every agent',{exact:true}).fill('Always write tests.');
 await page.getByRole('button',{name:'Save workspace settings',exact:true}).click();
 await expect.poll(async()=>(await (await request.get('/api/tenants')).json())[0].rules).toBe('Always write tests.');
 // Interface size and spellcheck are per-device preferences applied at once.
 await page.getByLabel('Interface size',{exact:true}).selectOption('110');
 await expect.poll(async()=>page.evaluate(()=>(document.body.style as CSSStyleDeclaration&{zoom:string}).zoom)).toBe('110%');
 await page.getByLabel('Interface size',{exact:true}).selectOption('100');
 // Frontier offers itself as an MCP server, with the exact commands to add it elsewhere.
 await page.locator('.desktop-settings nav button',{hasText:'MCP & Skills'}).click();
 await expect(page.locator('.self-mcp')).toContainText('Use Frontier from other agents');
 await expect(page.locator('.self-mcp pre').first()).toContainText('--mcp-server');
 // The setup wizard reopens from Agents & Providers and lists every tool it looked for.
 await page.locator('.desktop-settings nav button',{hasText:'Agents & Providers'}).click();
 await page.getByRole('button',{name:'Run the setup wizard again',exact:true}).click();
 await expect(page.locator('.wizard-tool')).toHaveCount(5,{timeout:60000});
 await expect(page.locator('.wizard-tool',{hasText:'DeepSeek Harness'})).toBeVisible();
 await page.getByRole('button',{name:'Skip for now',exact:true}).click();
 await page.getByRole('button',{name:'Settings',exact:true}).click();
 // The MCP catalog fills the add-server form.
 await page.locator('.desktop-settings nav button',{hasText:'MCP & Skills'}).click();
 await page.getByRole('button',{name:'Catalog',exact:true}).click();
 await page.locator('.mcp-catalog>button',{hasText:'Playwright browser'}).click();
 await expect(page.getByRole('dialog').getByLabel('Command',{exact:true})).toHaveValue('npx');
 await page.getByRole('dialog').getByRole('button',{name:'Save server',exact:true}).click();
 await expect(page.locator('.mcp-card')).toContainText('playwright');
 await page.locator('.desktop-settings nav button',{hasText:'Agents & Providers'}).click();
 await expect(page.getByRole('heading',{name:'Agents & providers'})).toBeVisible();
 // Every model card keeps its whole footer, delete button included, inside its own box.
 await expect(page.locator('.model-card').first()).toBeVisible();
 const clipped=await page.evaluate(()=>[...document.querySelectorAll('.model-card')].filter(c=>{const r=c.getBoundingClientRect();return [...c.querySelectorAll('.model-card-footer>*')].some(b=>{const q=b.getBoundingClientRect();return q.right>r.right+1||q.left<r.left-1})}).length);
 expect(clipped).toBe(0);
 await expect(page.locator('.tool-versions, .error-text').first()).toBeVisible({timeout:20000});
 await page.keyboard.press('Escape');

 // A question card: the agent asks mid-turn, the turn waits, and the chosen answer reaches it.
 await page.locator('.new-session-button').click();
 await page.getByLabel('Agent',{exact:true}).selectOption({label:'Claude'});
 await page.getByLabel('Ask Frontier',{exact:true}).fill('Style the button, but ask me first.');
 await page.getByRole('button',{name:'Send',exact:true}).click();
 const question=page.locator('.question-card');
 await expect(question).toContainText('Which colour should the button be?',{timeout:15000});
 // The view follows the turn as it grows, so the question card is in sight without scrolling (it used to stop short).
 await expect.poll(()=>page.evaluate(()=>{const sc=document.querySelector('.conversation-scroll') as HTMLElement;return sc.scrollHeight-sc.scrollTop-sc.clientHeight})).toBeLessThan(4);
 await question.getByRole('button',{name:'Green',exact:true}).click();
 await expect(page.locator('.agent-turn').last()).toContainText('You chose Green.',{timeout:15000});
 await expect(question).toHaveCount(0);

 // The task board: a task added by hand and moved along, in the Tasks panel.
 await page.getByRole('button',{name:'Open preview',exact:true}).click();
 await page.locator('.inspector-tabs button',{hasText:'Tasks'}).click();
 await page.getByLabel('New task',{exact:true}).fill('Add a dark theme');
 await page.getByRole('button',{name:'Add task',exact:true}).click();
 await expect(page.locator('.task-column.todo')).toContainText('Add a dark theme');
 await page.getByLabel('Status of Add a dark theme',{exact:true}).selectOption('doing');
 await expect(page.locator('.task-column.doing')).toContainText('Add a dark theme');

 // The turn ledger: one row per finished turn, and what the latest prompt was made of.
 await page.locator('.inspector-tabs button',{hasText:'Turns'}).click();
 await expect(page.locator('.turn-ledger')).toContainText('Latest prompt');
 await expect(page.locator('.ledger-part',{hasText:'Transcript'})).toBeVisible();
 expect(await page.locator('.ledger-table tbody tr').count()).toBeGreaterThan(0);
 // However many tabs there are, the close button stays inside the panel, even at its narrowest.
 const resizer=page.getByRole('separator',{name:'Resize contextual panel'});
 for(let i=0;i<15;i++)await resizer.press('ArrowRight');
 const panelBox=(await page.locator('.context-inspector').boundingBox())!,closeBox=(await page.getByRole('button',{name:'Close contextual panel'}).boundingBox())!;
 expect(closeBox.x+closeBox.width).toBeLessThanOrEqual(panelBox.x+panelBox.width);
 await page.locator('.inspector-tabs').screenshot({path:'test-results/inspector-tabs.png'});
 await page.locator('.inspector-tabs button',{hasText:'Tasks'}).click();

 // Pop out: the panel opens in its own window, which follows the project the main window has open.
 const [popup]=await Promise.all([page.waitForEvent('popup'),page.getByRole('button',{name:'Pop out panel',exact:true}).click()]);
 await expect(popup.locator('.task-column.doing')).toContainText('Add a dark theme',{timeout:15000});
 await expect(page.locator('.context-inspector')).toHaveCount(0);
 await popup.close();

 // Starter prompts by task: a Fix prompt fills the composer to edit before sending.
 await page.locator('.new-session-button').click();
 await page.locator('.starter-tabs').getByRole('tab',{name:'Fix',exact:true}).click();
 await page.screenshot({path:'test-results/starters.png'});
 await page.locator('.starter-prompts .suggestion-grid button',{hasText:'Fix a bug'}).click();
 await expect(page.getByLabel('Ask Frontier',{exact:true})).toHaveValue(/Reproduce it, find the root cause/);
 await page.getByLabel('Ask Frontier',{exact:true}).fill('');

 // The skills catalog installs a skill into the project, where the agents find it.
 await page.locator('.starter-tabs').getByRole('button',{name:'Skills catalog'}).click();
 await page.getByRole('button',{name:'Install Write tests',exact:true}).click();
 await expect(page.locator('.catalog-row',{hasText:'Write tests'})).toContainText('Installed');
 await expect(page.locator('.skill-list')).toContainText('write-tests');
 await page.keyboard.press('Escape');

 // The projects dashboard: every project with its state, last session and dev server.
 await page.getByRole('button',{name:'All projects'}).click();
 const card=page.locator('.dashboard-card',{hasText:'Authentication project'});
 await expect(card).toContainText('No dev server command');
 await expect(card.locator('.dashboard-last')).toContainText('Style the button, but ask me first.');
 await expect(card.locator('.dashboard-facts')).toContainText('this week');
 await page.screenshot({path:'test-results/dashboard.png'});
 await card.locator('.dashboard-name').click();
 await expect(page.locator('.projects-dashboard')).toHaveCount(0);

 // A VS Code theme file becomes Frontier's colours.
 await page.getByRole('button',{name:'Settings',exact:true}).click();
 await page.locator('.desktop-settings nav button',{hasText:'General'}).click();
 await page.getByRole('button',{name:/Import a VS Code theme/}).click();
 await page.locator('input[type=file][accept*=json]').setInputFiles({name:'Ocean.json',mimeType:'application/json',buffer:Buffer.from('{ /* a comment */ "name":"Ocean","type":"dark","colors":{"editor.background":"#0b1d2a","editor.foreground":"#d8e6f0","button.background":"#1f8acb",} }')});
 await expect(page.locator('.custom-theme')).toContainText('Ocean');
 expect(await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--background').trim())).toBe('#0b1d2a');
 // A shortcut rebound in Settings works at once.
 await page.getByRole('button',{name:'Change shortcut for All projects',exact:true}).click();
 await page.keyboard.press('Control+Alt+KeyP');
 await expect(page.locator('.shortcut-row',{hasText:'All projects'}).locator('kbd')).toHaveText('Ctrl Alt P');
 await page.screenshot({path:'test-results/theme-keys.png'});
 await page.locator('.shortcut-list h3').scrollIntoViewIfNeeded();
 await page.screenshot({path:'test-results/settings-spacing.png'});
 await page.keyboard.press('Escape');
 await expect(page.locator('.desktop-settings')).toHaveCount(0);
 await page.keyboard.press('Control+Alt+KeyP');
 await expect(page.locator('.projects-dashboard')).toBeVisible();
 await page.keyboard.press('Control+Shift+KeyD');
 await expect(page.locator('.projects-dashboard')).toBeVisible();  // The old binding no longer toggles it.
 await page.keyboard.press('Control+Alt+KeyP');

 // Pull requests, against a stand-in for gh: labels, reviewers, the stack, a review drafted and submitted, auto-merge.
 const pr={number:11,title:'Auth on the API',url:'https://github.com/me/app/pull/11',state:'open',draft:false,review:'review_required',base:'api',head:'auth',
  checks:{success:3,failure:0,pending:1},additions:40,deletions:3,labels:['backend'],requested:['ana'],reviews:[{author:'bo',state:'commented'}],auto_merge:null,mergeable:'mergeable',merge_state:'blocked',
  stack:{below:[{number:10,title:'Base API',url:'u10',headRefName:'api'}],above:[{number:12,title:'Login page',url:'u12',headRefName:'login'}],root_base:'main'}};
 const sent:{url:string;body:unknown}[]=[];
 await page.route(/\/git(\?|$)/,r=>r.fulfill({json:{repo:true,available:true,branch:'auth',upstream:'origin/auth',ahead:0,behind:0,entries:[],has_head:true}}));
 await page.route(/\/pr\/options/,r=>r.fulfill({json:{repo:'me/app',default_branch:'main',labels:[{name:'backend',color:'1d76db'},{name:'security',color:'d93f0b'}],people:['ana','bo'],bases:[{branch:'main',title:'The default branch',number:null},{branch:'api',title:'Base API',number:10}]}}));
 await page.route(/\/pr\/review\/draft/,r=>r.fulfill({json:{event:'request_changes',body:'The token is never checked.',model_name:'Claude'}}));
 await page.route(/\/pr\/(review|edit|merge)(\?|$)/,r=>{sent.push({url:r.request().url(),body:r.request().postDataJSON()});return r.fulfill({json:{pr}})});
 await page.route(/\/pr(\?|$)/,r=>r.fulfill({json:{available:true,pr}}));
 await page.locator('.new-session-button').click();
 await page.keyboard.press('Control+Shift+KeyG');
 const prBox=page.locator('.pr-section.has-pr');
 await expect(prBox).toContainText('#11');
 await expect(prBox.locator('.pr-stack')).toContainText('main');
 await expect(prBox.locator('.pr-stack')).toContainText('#12');
 await expect(prBox.locator('.pr-chips')).toContainText('backend');
 await prBox.getByRole('button',{name:'Review…'}).click();
 await prBox.getByRole('button',{name:'Draft with an agent'}).click();
 await expect(prBox.getByLabel('Review',{exact:true})).toHaveValue('The token is never checked.');
 await prBox.getByRole('button',{name:'Submit review'}).click();
 await prBox.getByRole('button',{name:'Reviewers & labels…'}).click();
 await prBox.locator('.pr-labels button',{hasText:'security'}).click();
 await prBox.getByRole('button',{name:'Merge…'}).click();
 await page.screenshot({path:'test-results/pull-request.png'});
 await prBox.getByRole('button',{name:'Merge when ready'}).click();
 await expect.poll(()=>sent.length).toBe(3);
 expect(sent.map(s=>s.body)).toEqual([{event:'request_changes',body:'The token is never checked.'},{add_labels:['security']},{method:'squash',auto:true,delete_branch:false}]);
 await page.unrouteAll({behavior:'ignoreErrors'});
 // Delete a whole chat from its menu: it asks first, then the conversation is gone from the list for good.
 await page.keyboard.press('Escape');
 const rows=page.locator('.session-list>button');
 const rowsBefore=await rows.count();
 expect(rowsBefore).toBeGreaterThan(0);
 const doomed=(await rows.first().innerText()).split('\n')[0];
 await rows.first().click({button:'right'});
 await page.getByRole('menu').getByRole('menuitem',{name:'Delete',exact:true}).click();
 await expect(page.getByRole('dialog')).toContainText('cannot be undone');
 await page.getByRole('button',{name:'Confirm',exact:true}).click();
 await expect.poll(()=>rows.count()).toBe(rowsBefore-1);
 await expect(page.getByText('Chat deleted')).toBeVisible();
 expect(doomed.length).toBeGreaterThan(0);
 expect(errors).toEqual([]);
});

test('a screenshot alone can be sent, without typing a message',async({page})=>{
 const request=page.request;
 // The browser server is shared across specs: set up the owner if this runs first, else sign in as it.
 const owner={username:'desktop-tester',password:'desktop-test-password-2026'};
 await request.post('/api/auth/setup',{data:owner});
 expect((await request.post('/api/auth/login',{data:owner})).ok()).toBeTruthy();
 const t=(await (await request.get('/api/tenants')).json())[0]?.id??(await (await request.post('/api/tenants',{data:{name:'Image only workspace'}})).json()).id;
 await request.post(`/api/t/${t}/models`,{data:{name:'Claude',provider:'claude_cli',model_name:'sonnet'}});
 await request.post(`/api/t/${t}/projects`,{data:{name:'Image project'}});
 await page.goto('/');
 await page.locator('.project-row',{hasText:'Image project'}).locator('.project-main').click();
 await page.locator('.new-session-button').click();
 await page.getByLabel('Agent',{exact:true}).selectOption({label:'Claude'});
 const send=page.getByRole('button',{name:'Send',exact:true});
 await expect(send).toBeDisabled();
 await page.locator('input[type=file][multiple]').setInputFiles({name:'shot.png',mimeType:'image/png',buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==','base64')});
 await expect(page.locator('.composer-attachments')).toContainText('shot.png');
 await expect(send).toBeEnabled();
 await send.click();
 await expect(page.locator('.user-message')).toContainText('Look at the attached image.');
 await expect(page.locator('.agent-turn')).toContainText('Done.',{timeout:15000});
});

test('Always allow on a permission card lets the same command run unasked, until it is removed in Project settings',async({page})=>{
 const request=page.request;
 const owner={username:'desktop-tester',password:'desktop-test-password-2026'};
 await request.post('/api/auth/setup',{data:owner});
 expect((await request.post('/api/auth/login',{data:owner})).ok()).toBeTruthy();
 const t=(await (await request.get('/api/tenants')).json())[0]?.id??(await (await request.post('/api/tenants',{data:{name:'Rules workspace'}})).json()).id;
 await request.post(`/api/t/${t}/models`,{data:{name:'Claude',provider:'claude_cli',model_name:'sonnet'}});
 await request.post(`/api/t/${t}/projects`,{data:{name:'Rules project'}});
 await page.goto('/');
 const row=page.locator('.project-row',{hasText:'Rules project'});
 await row.locator('.project-main').click();
 await page.locator('.new-session-button').click();
 await page.getByLabel('Agent',{exact:true}).selectOption({label:'Claude'});
 await page.getByLabel('What the agent may do',{exact:true}).selectOption('edit');
 const box=page.getByLabel('Ask Frontier',{exact:true}),send=page.getByRole('button',{name:'Send',exact:true});
 await box.fill('Please run my tests.');await send.click();
 const card=page.locator('.approval-card');
 await card.getByRole('button',{name:'Always allow npm test'}).click();
 await expect(page.locator('.agent-turn').last()).toContainText('Tests: allow.',{timeout:15000});
 // The second time no card appears: the project rule answers it.
 await box.fill('Run my tests again.');await send.click();
 await expect(page.locator('.agent-turn').last()).toContainText('Tests: allow.',{timeout:15000});
 await expect(card).toHaveCount(0);
 // Removing the rule in Project settings brings the card back.
 await row.locator('.project-main').click({button:'right'});
 await page.getByRole('menuitem',{name:'Project settings…'}).click();
 await page.getByRole('button',{name:'Stop allowing npm test'}).click();
 await expect(page.locator('.toast')).toContainText('npm test asks again');
 await page.keyboard.press('Escape');
 await box.fill('Run my tests once more.');await send.click();
 await expect(card.getByRole('button',{name:'Allow',exact:true})).toBeVisible({timeout:15000});
 await card.getByRole('button',{name:'Deny',exact:true}).click();
 await expect(page.locator('.agent-turn').last()).toContainText('Tests: deny.',{timeout:15000});
});
