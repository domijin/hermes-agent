import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, statSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import {
  observeShouldQueue,
  sendAuthorized,
  loadOrCreateSendToken,
  validateReactBody,
  resolveReactTarget,
} from './observe.js';

test('observeShouldQueue queues inbound DMs from others', () => {
  assert.equal(observeShouldQueue({ fromMe: false, chatId: '15550001111@s.whatsapp.net' }), true);
  assert.equal(observeShouldQueue({ fromMe: false, chatId: '100000000000001@lid' }), true);
});

test('observeShouldQueue queues group messages (fan-in includes groups)', () => {
  assert.equal(observeShouldQueue({ fromMe: false, chatId: '120363000000000001@g.us' }), true);
});

test('observeShouldQueue never queues the user\'s own messages', () => {
  assert.equal(observeShouldQueue({ fromMe: true, chatId: '15550001111@s.whatsapp.net' }), false);
  assert.equal(observeShouldQueue({ fromMe: true, chatId: '120363000000000001@g.us' }), false);
});

test('observeShouldQueue skips status broadcasts', () => {
  assert.equal(observeShouldQueue({ fromMe: false, chatId: 'status@broadcast' }), false);
});

test('observeShouldQueue tolerates missing/empty input', () => {
  // No fromMe flag (undefined → falsy) and no status marker → queueable.
  // Upstream guards (`!msg.message`, empty-body skip) catch genuinely empty
  // messages; this helper only encodes the mode decision.
  assert.equal(observeShouldQueue(), true);
  assert.equal(observeShouldQueue({ fromMe: false, chatId: '' }), true);
  assert.equal(observeShouldQueue({ fromMe: false }), true);
});

// ---------------------------------------------------------------------------
// Observe-mode send guard
// ---------------------------------------------------------------------------

test('sendAuthorized leaves non-observe modes unchanged (no token needed)', () => {
  assert.equal(sendAuthorized({ mode: 'self-chat', expectedToken: null, presentedToken: undefined }), true);
  assert.equal(sendAuthorized({ mode: 'bot', expectedToken: null, presentedToken: undefined }), true);
});

test('sendAuthorized fails closed in observe mode without a provisioned token', () => {
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: null, presentedToken: 'anything' }), false);
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: '', presentedToken: 'anything' }), false);
});

test('sendAuthorized rejects missing/empty/wrong token in observe mode', () => {
  const expected = 'a'.repeat(64);
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: expected, presentedToken: undefined }), false);
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: expected, presentedToken: '' }), false);
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: expected, presentedToken: 'b'.repeat(64) }), false);
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: expected, presentedToken: 'a'.repeat(63) }), false);
});

test('sendAuthorized accepts the exact token in observe mode', () => {
  const expected = 'c0ffee'.repeat(8);
  assert.equal(sendAuthorized({ mode: 'observe', expectedToken: expected, presentedToken: expected }), true);
});

test('loadOrCreateSendToken creates a 0600 64-hex token and is stable across calls', () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'hermes-wa-token-'));
  const tokenPath = path.join(dir, 'nested', 'cockpit_send_token');

  const first = loadOrCreateSendToken(tokenPath);
  assert.match(first, /^[0-9a-f]{64}$/);
  assert.equal(statSync(tokenPath).mode & 0o777, 0o600);
  assert.equal(readFileSync(tokenPath, 'utf8').trim(), first);

  const second = loadOrCreateSendToken(tokenPath);
  assert.equal(second, first); // existing file wins — no rotation on restart
});

// ---------------------------------------------------------------------------
// POST /react validation + target resolution
// ---------------------------------------------------------------------------

test('validateReactBody requires non-empty chatId and string reaction', () => {
  assert.equal(validateReactBody(null).ok, false);
  assert.equal(validateReactBody({}).ok, false);
  assert.equal(validateReactBody({ chatId: '', reaction: '😂' }).ok, false);
  assert.equal(validateReactBody({ chatId: '123@s.whatsapp.net' }).ok, false);
  assert.equal(validateReactBody({ chatId: '123@s.whatsapp.net', reaction: 42 }).ok, false);
  assert.deepEqual(validateReactBody({ chatId: '123@s.whatsapp.net', reaction: '😂' }), { ok: true });
  // Empty string removes an existing reaction in Baileys.
  assert.deepEqual(validateReactBody({ chatId: '123@s.whatsapp.net', reaction: '' }), { ok: true });
});

test('resolveReactTarget prefers explicit messageId and handles group participants', () => {
  const fallback = { remoteJid: '123@s.whatsapp.net', id: 'old-msg', fromMe: false };
  assert.deepEqual(
    resolveReactTarget({
      chatId: '123@s.whatsapp.net',
      messageId: 'exact-msg',
      participant: '123@s.whatsapp.net',
      lastInboundKey: fallback,
    }),
    { remoteJid: '123@s.whatsapp.net', id: 'exact-msg', fromMe: false },
  );
  assert.deepEqual(
    resolveReactTarget({
      chatId: '120363000000000002@g.us',
      messageId: 'grp-msg',
      participant: '555@s.whatsapp.net',
      lastInboundKey: fallback,
    }),
    {
      remoteJid: '120363000000000002@g.us',
      id: 'grp-msg',
      fromMe: false,
      participant: '555@s.whatsapp.net',
    },
  );
  assert.deepEqual(
    resolveReactTarget({ chatId: '123@s.whatsapp.net', lastInboundKey: fallback }),
    fallback,
  );
  assert.equal(resolveReactTarget({ chatId: '123@s.whatsapp.net' }), null);
});
