import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInThisContext } from 'node:vm';

// The DSH client is a single lazy browser bundle. Exercise its pure model and
// input helpers in isolation, without loading the module factory or a renderer.
const client = readFileSync(new URL('../lib/client.js', import.meta.url), 'utf8');
const begin = client.indexOf('    const CHANNEL =');
const end = client.indexOf('    const CSS =');
assert.ok(begin > 0 && end > begin);
const { createPanelModel, reminderInput, reminderDraft, suggestedTime } = runInThisContext(
  `(crypto => { ${client.slice(begin, end)} return { createPanelModel, reminderInput, reminderDraft, suggestedTime }; })`,
)(webcrypto);

const now = new Date(2026, 5, 9, 12, 0, 47).getTime();
const item = { id: 'abc', text: '喝水', due_at: now / 1000, status: 'due' };

test('quick choices retain seconds until a user manually changes the time', () => {
  for (const delay of [10, 20, 30]) {
    const choice = suggestedTime(delay, now);
    const draft = reminderDraft(null, [], item.text, choice, now);
    assert.equal(draft.action.due_at, now / 1000 + delay * 60);
  }
});

test('editing only the text preserves a precise or overdue deadline', () => {
  const time = reminderInput(item.due_at);
  assert.equal(time, '2026-06-09T12:00');
  for (const clock of [now - 60000, now + 60000]) {
    assert.deepEqual(reminderDraft(item, [item], ' 倒水 ', time, clock).action, {
      op: 'reminder.update', id: item.id, text: '倒水',
    });
    assert.equal(reminderDraft(item, [item], item.text, time, clock).action, undefined);
  }
});

test('only changed fields are submitted and new deadlines must be in range', () => {
  const later = reminderInput(item.due_at + 3600);
  const due_at = new Date(later).getTime() / 1000;
  assert.deepEqual(reminderDraft(item, [item], item.text, later, now).action, {
    op: 'reminder.update', id: item.id, due_at,
  });
  assert.deepEqual(reminderDraft(null, [], ' 提交 ', later, now).action, {
    op: 'reminder.add', text: '提交', due_at,
  });
  for (const value of ['2026-06-09T12:00', '2026-02-30T10:00', '2027-07-01T08:00']) {
    const draft = reminderDraft(null, [], item.text, value, now);
    assert.ok(draft.error);
    assert.equal(draft.action, undefined);
  }
});

test('a stale editor cannot silently overwrite an updated or removed reminder', () => {
  for (const items of [[], [{...item, text: '其他'}], [{...item, due_at: item.due_at + 10}]]) {
    const draft = reminderDraft(item, items, '修改', reminderInput(item.due_at), now);
    assert.ok(draft.error);
    assert.equal(draft.action, undefined);
  }
});

test('an old poll cannot replace an action result or its navigation', async t => {
  let resolvePoll;
  const old = new Promise(resolve => { resolvePoll = resolve; });
  const navigation = { revision: 1, section: 'notices' };
  const model = createPanelModel(async (_, endpoint) => {
    if (endpoint === 'mimi-pet/state') return old;
    return { ok: true, value: { state: { available: true, navigation }, message: '已更新' } };
  });
  t.after(() => model.dispose());
  const pending = model.refresh();
  await model.act({ op: 'command', text: '查看通知' });
  resolvePoll({ ok: true, value: { available: false } });
  await pending;
  assert.equal(model.getSnapshot().available, true);
  assert.equal(model.getSnapshot().feedback, '已更新');
  assert.deepEqual(model.claimNavigation(), navigation);
  assert.equal(model.claimNavigation(), null);
});

test('a successful save resolves before a slow refresh and preserves its feedback', async t => {
  let resolvePoll;
  const old = new Promise(resolve => { resolvePoll = resolve; });
  const model = createPanelModel(async (_, endpoint) => {
    if (endpoint === 'mimi-pet/state') return old;
    return { ok: true, value: { state: { available: true }, message: '已保存' } };
  });
  t.after(() => model.dispose());
  const save = model.act({ op: 'reminder.update', id: item.id, text: '倒水' });
  const first = await Promise.race([save, new Promise(resolve => setImmediate(() => resolve(null)))]);
  resolvePoll({ ok: true, value: { available: true } });
  assert.equal(first?.message, '已保存');
  await save;
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(model.getSnapshot().busy, false);
  assert.equal(model.getSnapshot().feedback, '已保存');
});
