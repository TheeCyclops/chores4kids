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
    const page = await browser.newPage({ viewport: { width: 1080, height: 1500 } });
    const errors = [];
    const consoleErrors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') consoleErrors.push(message.text()); });
    await page.route('https://workflow.test/', route => route.fulfill({ contentType: 'text/html',
      body: '<title>Chores4Kids workflow test</title><style>body{font:16px sans-serif;--primary-color:#007ca8;--primary-text-color:#24314a;--divider-color:#d3dce4;--card-background-color:white;--secondary-background-color:#f4f6f8;background:#f4f6f8}</style><script type="module" src="https://workflow.test/card.js"></script>' }));
    await page.route('https://workflow.test/card.js', route => route.fulfill({ contentType: 'text/javascript',
      body: fs.readFileSync(path.join(root, 'custom_components/chores4kids/www/chores4kids-card.js'), 'utf8') }));
    await page.goto('https://workflow.test/');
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
            schema_version: 2, active: true, definitions: {}, occurrences: {}, runs: {}, routines: {}, eligible: []
          } }
        }
      };
      document.body.append(card);
    });
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await page.getByRole('button', { name: 'Add chore', exact: true }).click();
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
    await page.getByRole('button', { name: 'Buy', exact: true }).click();
    await page.waitForFunction(() => window.calls.some(c => c.service === 'buy_shop_item'));
    await page.getByRole('button', { name: 'Archive', exact: true }).click();
    await page.getByText('Old chore', { exact: false }).waitFor();
    await page.evaluate(() => {
      window.card.hass.states['sensor.workflow'].attributes.runs = {
        morning: { id: 'morning', child_id: 'x', title: 'Morning', closed: false,
          starts_at: '2026-11-23T06:30:00-06:00', finish_at: '2026-11-23T07:40:00-06:00',
          steps: [{ id: 'teeth', title: 'Brush teeth', points: 1 }], checked: {}, bonus: 5, bonus_status: 'not_eligible' }
      };
      window.card.requestUpdate();
    });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('button', { name: 'Routines', exact: true }).click();
    await page.getByRole('button', { name: 'Check off', exact: true }).click();
    await page.waitForFunction(() => window.calls.some(c => c.data.action === 'check_step'));
    assert.equal(await page.evaluate(() => window.card.hass.states['sensor.points_x'].state), '70');
    await page.screenshot({ path: path.join(screenshotDir, 'chores4kids-workflow-narrow.png'), fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.evaluate(() => {
      window.card.hass.states['sensor.points_k'] = { entity_id: 'sensor.points_k', state: '50',
        attributes: { child_id: 'k', name: 'Kaia', slug: 'k', tasks: [] } };
      const w = window.card.hass.states['sensor.workflow'].attributes;
      w.capabilities = { multi_assignee_chores: true };
      w.definitions.bed = { id: 'bed', revision: 1, title: 'Make bed', points: 3, assignees: ['x', 'k'], assignee: null,
        enabled: true, schedule: { anchor: '2026-11-23', due_time: '08:00', unit: 'days', every: 1 } };
      window.card.requestUpdate();
    });
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await page.getByRole('button', { name: 'Edit future schedule', exact: true }).click();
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
    assert.deepEqual(errors, []);
    assert.deepEqual(consoleErrors, []);
    console.log('PASS: bundled card identity/content, quarterly save/retry, multi-assignment, ordered routine save, step/reward transport, archive, delete parent/confirmation/cancel/retry, deleted Library/Today filtering, pending reviews/history, admin controls, desktop/narrow viewport, no page/console errors.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
