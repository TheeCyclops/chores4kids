// Actual bundled-card checks with synthetic HA data. No household connection.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const root = path.resolve(__dirname, '..');
const screenshotDir = process.env.SCREENSHOT_DIR || os.tmpdir();
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || path.resolve(root, '../MagicMirror/node_modules/playwright'));

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1080, height: 1500 }, timezoneId: 'Pacific/Kiritimati' });
    await page.clock.install({ time: new Date('2026-11-28T12:00:00Z') });
    const errors = [];
    const consoleErrors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') consoleErrors.push(message.text()); });
    await page.route('https://workflow.test/', route => route.fulfill({ contentType: 'text/html',
      body: '<title>Chores4Kids workflow test</title><style>body{font:16px sans-serif;--primary-color:#007ca8;--primary-text-color:#24314a;--divider-color:#d3dce4;--card-background-color:white;--secondary-background-color:#f4f6f8;background:#f4f6f8}</style><script type="module" src="https://workflow.test/card.js"></script>' }));
    await page.route('https://workflow.test/card.js', route => route.fulfill({ contentType: 'text/javascript',
      body: fs.readFileSync(path.join(root, 'custom_components/chores4kids/www/chores4kids-card.js'), 'utf8') }));
    await page.goto('https://workflow.test/');
    assert.equal(page.url(), 'https://workflow.test/');
    assert.equal(await page.title(), 'Chores4Kids workflow test');
    await page.waitForFunction(() => customElements.get('chores4kids-card'));
    await page.evaluate(() => {
      const card = document.createElement('chores4kids-card');
      window.card = card;
      window.calls = [];
      card.setConfig({ mode: 'admin' });
      card.hass = { user: { is_admin: true }, language: 'en',
        callService: async (domain, service, data) => {
          window.calls.push({ domain, service, data });
          if (window.failNext) { window.failNext = false; throw new Error('Test save failure'); }
        },
        states: {
          'sensor.points_x': { entity_id: 'sensor.points_x', state: '70', attributes: { child_id: 'x', name: 'Xander', slug: 'x', tasks: [] } },
          'sensor.chores4kids_tasks': { entity_id: 'sensor.chores4kids_tasks', state: '1', attributes: { tasks: [], categories: [], archived_tasks: [{ title: 'Old chore', points: 3, status: 'approved', assigned_to: 'x' }] } },
          'sensor.chores4kids_shop': { entity_id: 'sensor.chores4kids_shop', state: '1', attributes: { items: [{ id: 'r', title: 'Movie night', price: 10, active: true }], purchases: [] } },
          'sensor.workflow': { entity_id: 'sensor.workflow', state: 'active', attributes: {
            schema_version: 2, active: true, definitions: {}, occurrences: {}, runs: {}, routines: {}, eligible: [],
            server_time: '2026-12-04T23:59:59-06:00', timezone: 'America/Chicago'
          } }
        }
      };
      document.body.append(card);
    });
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    const dateFallbacks = await page.evaluate(() => {
      const stamp = '2026-12-04T23:59:59-06:00';
      return [window.card._workflowToday({server_time:stamp,timezone:'Unknown/Zone'}),
        window.card._workflowToday({server_time:'invalid'}), window.card._formatDateISO(new Date())];
    });
    assert.equal(dateFallbacks[0], '2026-12-04');
    assert.equal(dateFallbacks[1], dateFallbacks[2]);
    await page.getByRole('button', { name: 'Add chore', exact: true }).click();
    assert.equal(await page.getByLabel('First due date').inputValue(), '2026-12-04');
    assert.equal(await page.getByLabel('Repeat immediately after parent approval', { exact: true }).count(), 0);
    await page.getByRole('button', { name: 'Cancel', exact: true }).click();
    await page.clock.runFor(2000);
    await page.getByRole('button', { name: 'Add chore', exact: true }).click();
    assert.equal(await page.getByLabel('First due date').inputValue(), '2026-12-05');
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-server-date-desktop.png'), fullPage: true });
    await page.getByLabel('Name', { exact: true }).fill('Change filter');
    await page.getByLabel('First due date').fill('2026-12-01');
    await page.locator('input[name="every"]').fill('3');
    await page.locator('select[name="unit"]').selectOption('months');
    await page.evaluate(() => { window.failNext = true; });
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.getByRole('alert').filter({ hasText: 'Test save failure' }).waitFor();
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.waitForFunction(() => window.calls.length === 2 && !window.card._wfBusy);
    const choreCalls = await page.evaluate(() => window.calls);
    assert.equal(choreCalls[0].data.payload.request_id, choreCalls[1].data.payload.request_id);
    assert.equal(choreCalls[1].data.payload.schedule.every, 3);
    assert.equal(choreCalls[1].data.payload.schedule.unit, 'months');
    assert.equal(choreCalls[1].data.payload.assignee, null);
    assert.equal('assignees' in choreCalls[1].data.payload, false);

    await page.getByRole('button', { name: 'Routines', exact: true }).click();
    await page.getByRole('button', { name: 'Add routine', exact: true }).click();
    await page.getByLabel('Name', { exact: true }).fill('Morning');
    await page.locator('input[name="person"]').check();
    await page.getByRole('button', { name: 'Add step', exact: true }).click();
    await page.getByLabel('Step 1', { exact: true }).fill('Get dressed');
    await page.getByRole('button', { name: 'Add step', exact: true }).click();
    await page.getByLabel('Step 2', { exact: true }).fill('Brush teeth');
    await page.getByRole('button', { name: 'Move step up', exact: true }).nth(1).click();
    assert.deepEqual(await page.evaluate(() => window.card._wfRoutine.steps.map(s => s.title)), ['Brush teeth', 'Get dressed']);
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-routine-editor.png'), fullPage: true });
    await page.getByRole('button', { name: 'Save routine', exact: true }).click();
    await page.waitForFunction(() => window.calls.length === 3 && !window.card._wfBusy);
    const routineCall = await page.evaluate(() => window.calls[2]);
    assert.equal(routineCall.data.action, 'save_routine');
    assert.deepEqual(routineCall.data.payload.people, ['x']);
    assert.deepEqual(routineCall.data.payload.steps.map(s => s.title), ['Brush teeth', 'Get dressed']);

    await page.getByRole('button', { name: 'Rewards', exact: true }).click();
    assert.equal(await page.getByText('Movie night', { exact: false }).first().isVisible(), true);
    assert.equal(await page.getByRole('button', { name: 'Buy', exact: true }).count(), 0);
    await page.evaluate(() => { window.failNext = true; });
    await page.getByRole('button', { name: 'Request', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: 'Test save failure' }).waitFor();
    await page.getByRole('button', { name: 'Request', exact: true }).click();
    await page.waitForFunction(() => window.calls.at(-1).data.action === 'request_reward' && !window.card._wfBusy);
    const requests = await page.evaluate(() => window.calls.slice(-2));
    assert.equal(requests[0].data.payload.request_id, requests[1].data.payload.request_id);
    assert.equal(requests[1].data.payload.child_id, 'x');
    assert.equal(requests[1].data.payload.item_id, 'r');
    assert.equal(await page.evaluate(() => window.card.hass.states['sensor.points_x'].state), '70');
    assert.equal(await page.evaluate(() => window.calls.some(c => c.service === 'buy_shop_item')), false);
    await page.evaluate(() => {
      window.card.hass.states['sensor.workflow'].attributes.reward_requests = {
        pending: { id: 'pending', child_id: 'x', item_id: 'r', title: 'Movie night', price: 10,
          status: 'awaiting_approval', revision: 1, submitted_at: '2026-12-04T08:00:00Z', reviewed_at: null }
      };
      window.card.requestUpdate();
    });
    await page.getByText(/awaiting approval/).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Request', exact: true }).isDisabled(), true);
    const beforeNoParent = await page.evaluate(() => window.calls.length);
    await page.getByRole('button', { name: 'Approve reward', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: 'Select Dad or Mom' }).waitFor();
    assert.equal(await page.evaluate(() => window.calls.length), beforeNoParent);
    await page.getByLabel('Reviewing parent for Movie night', { exact: true }).selectOption('mom');
    await page.evaluate(() => { window.failNext = true; });
    await page.getByRole('button', { name: 'Approve reward', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: 'Test save failure' }).waitFor();
    await page.getByRole('button', { name: 'Approve reward', exact: true }).click();
    await page.waitForFunction(() => !window.card._wfBusy);
    const reviews = await page.evaluate(() => window.calls.slice(-2));
    assert.equal(reviews[0].data.payload.request_id, reviews[1].data.payload.request_id);
    assert.deepEqual({ ...reviews[1].data.payload, request_id: undefined },
      { id: 'pending', revision: 1, decision: 'approve', parent_id: 'mom', request_id: undefined });
    assert.equal(await page.evaluate(() => window.card.hass.states['sensor.points_x'].state), '70');
    await page.evaluate(() => {
      const r = window.card.hass.states['sensor.workflow'].attributes.reward_requests.pending;
      Object.assign(r, { status: 'approved', revision: 2, reviewed_parent_id: 'mom', reviewed_parent_name: 'Mom' });
      window.card.hass.states['sensor.chores4kids_shop'].attributes.purchases = [
        { id: 'prior', child_id: 'x', title: 'Old reward', price: 7 },
        { id: 'approved', child_id: 'x', title: 'Movie night', price: 10 }
      ];
      window.card.requestUpdate();
    });
    await page.getByText(/Reviewed by Mom/).waitFor();
    await page.getByText('Old reward · Xander · 7 points', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Request', exact: true }).isEnabled(), true);
    await page.evaluate(() => {
      window.card.hass.states['sensor.workflow'].attributes.reward_requests.rejected = {
        id: 'rejected', child_id: 'x', item_id: 'r', title: 'Another movie', price: 10,
        status: 'awaiting_approval', revision: 1
      };
      window.card.requestUpdate();
    });
    await page.getByLabel('Reviewing parent for Another movie', { exact: true }).selectOption('dad');
    await page.getByRole('button', { name: 'Reject reward', exact: true }).click();
    await page.waitForFunction(() => window.calls.at(-1).data.payload.decision === 'reject' && !window.card._wfBusy);
    assert.equal(await page.evaluate(() => window.calls.at(-1).data.payload.parent_id), 'dad');
    assert.equal(await page.evaluate(() => window.card.hass.states['sensor.points_x'].state), '70');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-reward-requests-narrow.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.setViewportSize({ width: 1080, height: 1500 });
    await page.getByRole('button', { name: 'Archive', exact: true }).click();
    await page.getByText('Old chore', { exact: false }).waitFor();
    await page.evaluate(() => {
      window.card.hass.states['sensor.workflow'].attributes.server_time = '2026-12-05T08:00:00-06:00';
      window.card.hass.states['sensor.workflow'].attributes.runs = {
        morning: { id: 'morning', child_id: 'x', title: 'Morning', closed: false,
          starts_at: '2026-12-05T06:30:00-06:00', finish_at: '2026-12-05T07:40:00-06:00',
          steps: [{ id: 'teeth', title: 'Brush teeth', points: 1 }], checked: {}, bonus: 5, bonus_status: 'not_eligible' }
      };
      window.card.requestUpdate();
    });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('button', { name: 'Routines', exact: true }).click();
    await page.locator('details.routine summary').click();
    await page.getByRole('button', { name: 'Complete', exact: true }).click();
    await page.waitForFunction(() => window.calls.some(c => c.data.action === 'check_step'));
    assert.equal(await page.evaluate(() => window.card.hass.states['sensor.points_x'].state), '70');
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-workflow-narrow.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.evaluate(() => {
      window.card.hass.states['sensor.points_k'] = { entity_id: 'sensor.points_k', state: '50',
        attributes: { child_id: 'k', name: 'Kaia', slug: 'k', tasks: [] } };
      const w = window.card.hass.states['sensor.workflow'].attributes;
      w.capabilities = { multi_assignee_chores: true, repeat_after_approval: true };
      w.definitions.bed = { id: 'bed', revision: 1, title: 'Make bed', points: 3, assignees: ['x', 'k'], assignee: null,
        enabled: true, schedule: { anchor: '2026-11-28', due_time: '08:00', unit: 'days', every: 1 } };
      window.card.requestUpdate();
    });
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await page.getByRole('button', { name: 'Edit future schedule', exact: true }).click();
    assert.equal(await page.getByLabel('First due date').inputValue(), '2026-11-28');
    await page.getByText('First due date is the original schedule anchor', { exact: false }).waitFor();
    await page.getByLabel('Repeat immediately after parent approval', { exact: true }).check();
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-repeat-approval-narrow.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    assert.equal(await page.locator('input[name="assignee"]:checked').count(), 2);
    await page.getByLabel('Name', { exact: true }).fill('Make beds');
    await page.evaluate(() => { window.failNext = true; });
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.getByRole('alert').filter({ hasText: 'Test save failure' }).waitFor();
    assert.equal(await page.locator('input[name="assignee"]:checked').count(), 2);
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.waitForFunction(() => !window.card._wfBusy && !window.card._wfEdit);
    const multiCalls = await page.evaluate(() => window.calls.slice(-2));
    assert.deepEqual(multiCalls[1].data.payload.assignees, ['x', 'k']);
    assert.equal('assignee' in multiCalls[1].data.payload, false);
    assert.equal(multiCalls[0].data.payload.request_id, multiCalls[1].data.payload.request_id);
    assert.equal(multiCalls[1].data.payload.schedule.repeat_after_approval, true);
    assert.equal(multiCalls[1].data.payload.schedule.anchor, '2026-11-28');
    await page.getByRole('button', { name: 'Edit future schedule', exact: true }).click();
    await page.getByLabel('Kaia', { exact: true }).uncheck();
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.waitForFunction(() => !window.card._wfBusy && !window.card._wfEdit);
    assert.deepEqual(await page.evaluate(() => window.calls.at(-1).data.payload.assignees), ['x']);
    await page.getByRole('button', { name: 'Edit future schedule', exact: true }).click();
    await page.getByLabel('Kaia', { exact: true }).uncheck();
    await page.getByLabel('Xander', { exact: true }).uncheck();
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.waitForFunction(() => !window.card._wfBusy && !window.card._wfEdit);
    assert.deepEqual(await page.evaluate(() => window.calls.at(-1).data.payload.assignees), []);
    await page.evaluate(() => {
      delete window.card.hass.states['sensor.points_k'];
      window.card.hass.states['sensor.workflow'].attributes.capabilities = {};
      window.card.requestUpdate();
    });
    await page.getByRole('button', { name: 'Edit future schedule', exact: true }).click();
    assert.equal(await page.locator('input[name="assignee"]:checked').count(), 1);
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-multi-assignment-narrow.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.getByRole('button', { name: 'Save future schedule' }).click();
    await page.waitForFunction(() => !window.card._wfBusy && !window.card._wfEdit);
    assert.deepEqual(await page.evaluate(() => window.calls.at(-1).data.payload.assignees), ['x', 'k']);
    await page.evaluate(() => {
      window.card.hass.states['sensor.workflow'].attributes.capabilities.delete_chore = true;
      window.card.requestUpdate();
    });
    await page.getByRole('button', { name: 'Edit future schedule', exact: true }).click();
    await page.getByRole('button', { name: 'Delete chore', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: 'Select Dad or Mom' }).waitFor();
    await page.getByLabel('Deleting parent', { exact: true }).selectOption('mom');
    const beforeDelete = await page.evaluate(() => window.calls.length);
    page.once('dialog', dialog => dialog.dismiss());
    await page.getByRole('button', { name: 'Delete chore', exact: true }).click();
    assert.equal(await page.evaluate(() => window.calls.length), beforeDelete);
    await page.evaluate(() => { window.failNext = true; });
    page.once('dialog', dialog => { assert.match(dialog.message(), /Pending reviews, history, points and routine steps will be kept/); return dialog.accept(); });
    await page.getByRole('button', { name: 'Delete chore', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: 'Test save failure' }).waitFor();
    page.once('dialog', dialog => dialog.accept());
    await page.getByRole('button', { name: 'Delete chore', exact: true }).click();
    await page.waitForFunction(() => !window.card._wfBusy && !window.card._wfEdit);
    const deletions = await page.evaluate(() => window.calls.slice(-2));
    assert.equal(deletions[0].data.payload.request_id, deletions[1].data.payload.request_id);
    assert.equal(deletions[1].data.action, 'delete_chore');
    assert.deepEqual({ ...deletions[1].data.payload, request_id: undefined },
      { id: 'bed', revision: 1, parent_id: 'mom', request_id: undefined });
    await page.evaluate(() => {
      const w = window.card.hass.states['sensor.workflow'].attributes;
      w.definitions.bed.deleted_at = '2026-11-28T08:00:00Z';
      w.definitions.bed.enabled = false;
      w.definitions.bed.revision = 2;
      w.occurrences = Object.fromEntries(['open','approved','awaiting_approval','cancelled'].map(status => [status,
        { id: status, definition_id: 'bed', title: 'Deleted ' + status, status, original_assignee: 'x', completed_by: 'x', points: 3 }]));
      w.eligible = [{ ...w.occurrences.open, due: '2026-11-28T08:00:00Z', available_to_anyone: true }];
      window.card.requestUpdate();
    });
    assert.equal(await page.getByRole('button', { name: 'Edit future schedule', exact: true }).count(), 0);
    await page.getByRole('button', { name: 'Today', exact: true }).click();
    assert.equal(await page.getByText(/^Deleted /).count(), 0);
    await page.getByRole('button', { name: 'Approvals', exact: true }).click();
    await page.getByText('Deleted awaiting_approval', { exact: false }).waitFor();
    await page.getByRole('button', { name: 'Reject', exact: true }).click();
    await page.waitForFunction(() => window.calls.at(-1).data.action === 'review_chore');
    await page.getByRole('button', { name: 'Archive', exact: true }).click();
    await page.getByText('Deleted approved', { exact: false }).waitFor();
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-delete-history-narrow.png'), fullPage: true });
    await page.evaluate(() => { window.card.hass.user.is_admin = false; window.card.requestUpdate(); });
    await page.waitForFunction(() => !Array.from(window.card.shadowRoot.querySelectorAll('nav button')).some(b => b.textContent === 'Library'));
    const beforeDenied = await page.evaluate(() => window.calls.length);
    await page.evaluate(() => window.card._deleteWorkflowChore({ id: 'bed', revision: 1, title: 'Denied' }, 'dad'));
    assert.equal(await page.evaluate(() => window.calls.length), beforeDenied);
    await page.getByRole('button', { name: 'Rewards', exact: true }).click();
    assert.equal(await page.getByRole('button', { name: 'Approve reward', exact: true }).count(), 0);
    assert.equal(await page.getByRole('button', { name: 'Reject reward', exact: true }).count(), 0);
    await page.evaluate(() => window.card._reviewWorkflowReward({ id: 'rejected', revision: 1 }, 'approve'));
    assert.equal(await page.evaluate(() => window.calls.length), beforeDenied);
    assert.deepEqual(errors, []);
    assert.deepEqual(consoleErrors, []);
    console.log('PASS: bundled card identity/content, HA server-date default despite stale browser clock, elapsed midnight, preserved edit anchor, capability-gated repeat-after-approval save/retry, quarterly save/retry, multi-assignment, ordered routine save, step transport, reward request/review identity/retry/history, no optimistic spending, archive, delete parent/confirmation/cancel/retry, deleted Library/Today filtering, pending reviews/history, admin controls, desktop/narrow viewport, no page/console errors.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
