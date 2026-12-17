import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { PetRuntime } from '../lib/pet-runtime.js';

function fixture(t, getAuthUrl, config = {}) {
  const launches = [];
  const runtime = new PetRuntime({
    getConfig: () => config,
    getAuthUrl,
    packageDir: process.cwd(),
    env: {},
    exists: () => true,
    spawnProcess(python, args, options) {
      const child = new EventEmitter();
      child.stdin = new PassThrough();
      child.stdout = new PassThrough();
      child.stderr = new PassThrough();
      child.stdin.on('data', () => child.emit('exit', 0));
      launches.push({ child, python, args, ...options });
      return child;
    },
  });
  t.after(() => runtime.dispose());
  return { runtime, launches };
}

test('local startup needs no DSH login URL and still syncs the companion panel', async t => {
  const { runtime, launches } = fixture(t, () => '');
  runtime.start();
  runtime.start();
  assert.equal(launches.length, 1);
  assert.equal(runtime.startTimer, null);
  const { child, env } = launches[0];
  assert.equal(env.MIMI_DSH_AUTH_URL, '');
  assert.equal(env.MIMI_DSH_HOST, '');
  assert.equal(env.MIMI_COMPANION_IPC, 'stdio-v1');
  const snapshot = { reminders: [], notices: [] };
  child.stdout.write(`MIMI/1 ${JSON.stringify({ type: 'ready', sequence: 1, snapshot })}\n`);
  assert.equal(runtime.state().available, true);
  await runtime.stop();
  assert.equal(runtime.state().phase, 'stopped');
  runtime.start();
  assert.equal(launches.length, 2);
});

test('an unavailable connection does not block the desktop window', t => {
  const { runtime, launches } = fixture(t, () => { throw new Error('connection unavailable'); });
  runtime.start();
  assert.equal(launches.length, 1);
  assert.equal(launches[0].env.MIMI_DSH_HOST, '');
});

test('older hosts still supply their launch URL and configured Python', t => {
  const url = 'http://127.0.0.1:4321/';
  const { runtime, launches } = fixture(t, () => url, { python: 'custom-python' });
  runtime.start();
  assert.equal(launches[0].python, 'custom-python');
  assert.equal(launches[0].env.MIMI_DSH_AUTH_URL, url);
  assert.equal(launches[0].env.MIMI_DSH_HOST, '127.0.0.1:4321');
});

test('a disabled pet never starts', t => {
  const { runtime, launches } = fixture(t, null, { enabled: false });
  assert.equal(runtime.start().phase, 'disabled');
  assert.equal(launches.length, 0);
});

test('an early exit reports how to recover and permits retry', t => {
  const { runtime, launches } = fixture(t, undefined);
  runtime.start();
  launches[0].child.emit('exit', 3);
  assert.equal(runtime.state().phase, 'error');
  assert.match(runtime.state().message, /已在运行/);
  runtime.start();
  launches[1].child.emit('exit', 2);
  assert.equal(runtime.state().phase, 'error');
  assert.match(runtime.state().message, /PySide6/);
});

test('a startup crash reports its last stderr line without splitting UTF-8', async t => {
  const { runtime, launches } = fixture(t, undefined);
  runtime.start();
  const bytes = Buffer.from('Traceback (most recent call last):\nRuntimeError: 无法确认 Mimi 是否已在运行\n');
  const cut = bytes.indexOf(Buffer.from('无')) + 1;
  launches[0].child.stderr.write(bytes.subarray(0, cut));
  launches[0].child.stderr.write(bytes.subarray(cut));
  await new Promise(resolve => setImmediate(resolve));
  launches[0].child.emit('exit', 1);
  assert.equal(runtime.state().message, 'Mimi 启动失败：RuntimeError: 无法确认 Mimi 是否已在运行');

  // Qt warnings on a clean exit are not presented as the failure cause.
  runtime.start();
  launches[1].child.stderr.write('qt.qpa.fonts: Populating font family aliases\n');
  await new Promise(resolve => setImmediate(resolve));
  launches[1].child.emit('exit', 0);
  assert.equal(runtime.state().phase, 'error');
  assert.match(runtime.state().message, /启动时退出了/);
});
