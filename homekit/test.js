'use strict';

// All writes go to this in-memory controller. Never publish or invoke the CLI.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { create, reading } = require('./accessory');

function fixture(changes = {}) {
  const now = Date.now() / 1000;
  const data = {
    api: true,
    valid: true,
    fault: false,
    phase: 'idle',
    temp: 17,
    checked: now,
    reported: now,
  };
  const calls = [];
  const props = {
    id: 'test-device',
    read: () => data,
    paired: () => true,
    allowed: () => true,
    execute: async (op) => {
      calls.push(op);
      data.phase = op === 'start' ? 'active' : 'idle';
    },
    ...changes,
  };
  const hw = create(props);
  return { ...hw, data, calls, set: (value) => hw.on.handleSetRequest(value) };
}

test('a published state change, poll, or Siri read cannot turn on heat', async () => {
  const f = fixture();
  assert.equal(await f.temperature.handleGetRequest(), 17);
  assert.equal(await f.on.handleGetRequest(), false);
  f.data.phase = 'active';
  f.data.temp = 81;
  f.sync();
  assert.equal(await f.on.handleGetRequest(), true);
  assert.equal(await f.temperature.handleGetRequest(), 81);
  assert.deepEqual(f.calls, []);
});

test('authenticated on, duplicate on, off and duplicate off', async () => {
  const f = fixture();
  await f.set(true);
  assert.equal(await f.on.handleGetRequest(), true);
  await f.set(true);
  await f.set(false);
  await f.set(false);
  assert.deepEqual(f.calls, ['start', 'stop']);
});

test('pairing alone does not permit start, stop remains available', async () => {
  const f = fixture({ allowed: () => false });
  await assert.rejects(f.set(true));
  f.data.phase = 'active';
  await f.set(false);
  assert.deepEqual(f.calls, ['stop']);
});

test('no one can write before pairing', async () => {
  const f = fixture({ paired: () => false });
  await assert.rejects(f.set(true));
  f.data.phase = 'active';
  await assert.rejects(f.set(false));
  assert.deepEqual(f.calls, []);
});

test('a cached idle sample cannot swallow an explicit Off', async () => {
  const f = fixture();
  f.data.reported -= 120;
  await f.set(false);
  await f.set(false);
  assert.deepEqual(f.calls, ['stop']);
  f.data.reported += 1;
  await f.set(false);
  assert.deepEqual(f.calls, ['stop', 'stop']);
});

test('two Off writes share one command, then a late idle report updates Home', async () => {
  let finish;
  let sends = 0;
  const f = fixture({
    timeout: 15,
    execute: async () => {
      sends++;
      await new Promise((resolve) => {
        finish = resolve;
      });
      f.data.phase = 'idle';
    },
  });
  f.data.phase = 'active';
  f.sync();
  const events = [];
  f.on.on('change', (change) => events.push(change.newValue));
  await Promise.all([assert.rejects(f.set(false)), assert.rejects(f.set(false))]);
  assert.equal(sends, 1);
  assert.equal(await f.on.handleGetRequest(), true);
  assert.ok(!events.includes(false));
  finish();
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(events.includes(false));
  assert.equal(await f.on.handleGetRequest(), false);
});

test('reject stale, missing, pending, faulted or scheduled starts', async () => {
  for (const state of [
    { valid: false },
    { api: false },
    { checked: 0 },
    { reported: 0 },
    { temp: null },
    { fault: true },
    { pending_start: true },
    { phase: 'scheduled' },
    { phase: 'unknown' },
    { phase: 'ended' },
  ]) {
    const f = fixture();
    Object.assign(f.data, state);
    await assert.rejects(f.set(true));
    assert.deepEqual(f.calls, []);
  }
  assert.equal(reading(null), null);
});

test('stale reads report a communication error instead of the last temperature', async () => {
  const f = fixture();
  f.data.checked = 1;
  await assert.rejects(f.temperature.handleGetRequest());
  await assert.rejects(f.on.handleGetRequest());
});

test('a stale state can still request a stop', async () => {
  const f = fixture();
  f.data.valid = false;
  await assert.rejects(f.set(false));
  assert.deepEqual(f.calls, ['stop']);
});

test('late, duplicate and unconfirmed commands never report success or retry', async () => {
  let count = 0;
  let finish;
  const f = fixture({
    timeout: 20,
    execute: () => {
      count++;
      return new Promise((r) => {
        finish = r;
      });
    },
  });
  const first = assert.rejects(f.set(true));
  await assert.rejects(f.set(true));
  await first;
  await assert.rejects(f.set(true));
  finish();
  assert.equal(count, 1);
  const g = fixture({ execute: async () => {} });
  await assert.rejects(g.set(true));
});

test('stopping can overtake an in-flight start', async () => {
  let finish;
  const calls = [];
  const f = fixture({
    execute: async (op) => {
      calls.push(op);
      if (op === 'start')
        await new Promise((r) => {
          finish = r;
        });
    },
  });
  const pending = assert.rejects(f.set(true));
  await f.set(false);
  finish();
  await pending;
  assert.deepEqual(calls, ['start', 'stop']);
});
