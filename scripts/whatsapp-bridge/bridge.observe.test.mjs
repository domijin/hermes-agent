// Observe mode end to end: bridge.js spawned with Baileys stubbed (as in bridge.auth.test.mjs).
//
// Observe mode keeps every upstream guarantee (the session bearer on every route, refusing to start
// without HERMES_WHATSAPP_BRIDGE_TOKEN) and adds: inbound from others (DMs + groups) is queued, the
// user's own messages are not, and /send and /react also require the cockpit token.
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { test } from 'node:test';

const freePort = () => new Promise((resolve, reject) => {
  const server = createServer().once('error', reject).listen(0, '127.0.0.1', () => {
    const { port } = server.address();
    server.close(() => resolve(port));
  });
});

const OTHER = '15550002222@s.whatsapp.net';
const GROUP = '120363000000000001@g.us';
const BEARER_TOKEN = 'bridge-observe-test-token';
const COCKPIT_TOKEN = 'c0ffee'.repeat(8);

async function startBridge({ mode, bearer = BEARER_TOKEN }) {
  const dir = mkdtempSync(path.join(tmpdir(), 'hermes-bridge-observe-'));
  const bridge = new URL('./bridge.js', import.meta.url);
  const baileys = import.meta.resolve('@whiskeysockets/baileys');
  const stub = path.join(dir, 'socket.mjs');
  const loader = path.join(dir, 'loader.mjs');
  const sentFile = path.join(dir, 'sent.log');
  const tokenFile = path.join(dir, 'cockpit_send_token');
  writeFileSync(tokenFile, `${COCKPIT_TOKEN}\n`, { mode: 0o600 });
  // A paired session that opens at once, then delivers one DM and one group message from others
  // and one message the user typed. Sends are recorded, never sent.
  writeFileSync(stub, `
    export * from ${JSON.stringify(baileys)};
    import { initAuthCreds } from ${JSON.stringify(baileys)};
    import { EventEmitter } from 'node:events';
    import { appendFileSync } from 'node:fs';
    export async function useMultiFileAuthState() {
      const creds = initAuthCreds();
      creds.me = { id: '15550001111:1@s.whatsapp.net' };
      return { state: { creds }, saveCreds() {} };
    }
    export async function fetchLatestBaileysVersion() { return { version: [2, 3000, 1] }; }
    export async function fetchLatestWaWebVersion() { return { version: [2, 3000, 1] }; }
    export function makeWASocket({ auth }) {
      const record = (line) => appendFileSync(${JSON.stringify(sentFile)}, line + '\\n');
      const socket = {
        ev: new EventEmitter(), ws: new EventEmitter(), authState: auth,
        user: { id: '15550001111:1@s.whatsapp.net' },
        async sendMessage(jid, content) { record('send ' + jid + ' ' + JSON.stringify(content)); return { key: { id: 'SENT-' + jid } }; },
        async sendPresenceUpdate() {},
        async readMessages() {},
        async groupMetadata() { return { subject: 'g', participants: [] }; },
        updateMediaMessage() {},
      };
      setImmediate(() => {
        socket.ev.emit('connection.update', { connection: 'open' });
        setTimeout(() => socket.ev.emit('messages.upsert', { type: 'notify', messages: [
          { key: { remoteJid: ${JSON.stringify(OTHER)}, fromMe: false, id: 'IN-DM' }, message: { conversation: 'hello' }, messageTimestamp: 1 },
          { key: { remoteJid: ${JSON.stringify(GROUP)}, participant: '15550003333@s.whatsapp.net', fromMe: false, id: 'IN-GROUP' }, message: { conversation: 'group hello' }, messageTimestamp: 2 },
          { key: { remoteJid: ${JSON.stringify(OTHER)}, fromMe: true, id: 'OWN-1' }, message: { conversation: 'my own reply' }, messageTimestamp: 3 },
        ] }), 50);
      });
      return socket;
    }
  `);
  writeFileSync(loader, `
    export async function resolve(specifier, context, next) {
      if (specifier === '@whiskeysockets/baileys' && context.parentURL === ${JSON.stringify(bridge.href)}) {
        return { url: ${JSON.stringify(pathToFileURL(stub).href)}, shortCircuit: true };
      }
      return next(specifier, context);
    }
  `);
  const port = await freePort();
  const env = { PATH: process.env.PATH, SystemRoot: process.env.SystemRoot, TEMP: dir, TMP: dir, HERMES_HOME: dir,
    WHATSAPP_MODE: mode, WHATSAPP_SEND_TOKEN_FILE: tokenFile };
  if (bearer) env.HERMES_WHATSAPP_BRIDGE_TOKEN = bearer;
  const child = spawn(process.execPath, ['--no-warnings', '--experimental-loader', pathToFileURL(loader).href,
    fileURLToPath(bridge), '--session', path.join(dir, 'session'), '--port', String(port)], { windowsHide: true, env });
  let output = '';
  child.stdout.setEncoding('utf8').on('data', chunk => { output += chunk; });
  child.stderr.setEncoding('utf8').on('data', chunk => { output += chunk; });
  const request = (method, route, body, headers = {}) => fetch(`http://127.0.0.1:${port}${route}`, {
    method,
    headers: body ? { ...headers, 'content-type': 'application/json' } : headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  const stop = async () => {
    if (child.exitCode === null) {
      const exited = new Promise(resolve => child.once('exit', resolve));
      child.kill();
      await exited;
    }
    rmSync(dir, { recursive: true, force: true });
  };
  return { child, request, stop, sent: () => { try { return readFileSync(sentFile, 'utf8'); } catch { return ''; } },
    output: () => output };
}

const bearer = { authorization: `Bearer ${BEARER_TOKEN}` };
const cockpit = { ...bearer, 'x-cockpit-token': COCKPIT_TOKEN };

async function waitReady(bridge) {
  for (let attempt = 0; attempt < 100; attempt++) {
    assert.equal(bridge.child.exitCode, null, bridge.output());
    const response = await bridge.request('GET', '/health', undefined, bearer).catch(() => null);
    if (response && response.status === 200 && (await response.json()).status === 'connected') return;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert.fail(`bridge never connected: ${bridge.output()}`);
}

async function waitForQueue(bridge, count) {
  await waitReady(bridge);
  let queued = [];
  for (let attempt = 0; attempt < 100 && queued.length < count; attempt++) {
    assert.equal(bridge.child.exitCode, null, bridge.output());
    const response = await bridge.request('GET', '/messages', undefined, bearer).catch(() => null);
    if (response && response.status === 200) queued = queued.concat(await response.json());
    if (queued.length < count) await new Promise(resolve => setTimeout(resolve, 100));
  }
  return queued;
}

test('observe mode still refuses to start without the session bearer secret', async () => {
  const bridge = await startBridge({ mode: 'observe', bearer: '' });
  try {
    const code = await new Promise(resolve => bridge.child.once('exit', resolve));
    assert.notEqual(code, 0);
    assert.match(bridge.output(), /HERMES_WHATSAPP_BRIDGE_TOKEN is required/);
  } finally {
    await bridge.stop();
  }
});

test('observe mode queues inbound from others, never the user\'s own, and locks send and react behind the cockpit token', async () => {
  const bridge = await startBridge({ mode: 'observe' });
  try {
    const queued = await waitForQueue(bridge, 2);
    assert.deepEqual(queued.map(event => event.messageId).sort(), ['IN-DM', 'IN-GROUP'], bridge.output());

    const health = await (await bridge.request('GET', '/health', undefined, bearer)).json();
    assert.equal(health.capabilities.react, true);

    const message = { chatId: OTHER, message: 'approved reply' };
    const reaction = { chatId: OTHER, reaction: '👍' };
    for (const [route, body] of [['/send', message], ['/react', reaction]]) {
      assert.equal((await bridge.request('POST', route, body)).status, 401, route);  // no bearer
      const locked = await bridge.request('POST', route, body, bearer);  // bearer, no cockpit token
      assert.equal(locked.status, 403, route);
      assert.deepEqual(await locked.json(), { error: 'observe_mode_send_locked' });
      const wrong = await bridge.request('POST', route, body, { ...bearer, 'x-cockpit-token': 'b'.repeat(48) });
      assert.equal(wrong.status, 403, route);
    }
    assert.equal(bridge.sent(), '');

    assert.equal((await bridge.request('POST', '/send', message, cockpit)).status, 200, bridge.output());
    // No messageId: falls back to the chat's latest inbound message.
    const reacted = await bridge.request('POST', '/react', reaction, cockpit);
    assert.equal(reacted.status, 200, bridge.output());
    assert.match(bridge.sent(), /"react":\{"text":"👍","key":\{"remoteJid":"15550002222@s\.whatsapp\.net","id":"IN-DM","fromMe":false\}\}/);
    const groupReaction = { chatId: GROUP, reaction: '✅', messageId: 'IN-GROUP', participant: '15550003333@s.whatsapp.net' };
    assert.equal((await bridge.request('POST', '/react', groupReaction, cockpit)).status, 200);
    assert.match(bridge.sent(), /"participant":"15550003333@s\.whatsapp\.net"/);
    assert.equal((await bridge.request('POST', '/react', { chatId: '15550004444@s.whatsapp.net', reaction: '👍' }, cockpit)).status, 404);
    assert.equal((await bridge.request('POST', '/react', { chatId: OTHER }, cockpit)).status, 400);
  } finally {
    await bridge.stop();
  }
});

test('self-chat mode is unchanged: others are not queued and the bearer alone sends', async () => {
  const bridge = await startBridge({ mode: 'self-chat' });
  try {
    await waitReady(bridge);
    await new Promise(resolve => setTimeout(resolve, 300));  // the stub's inbound batch has landed
    const queued = await (await bridge.request('GET', '/messages', undefined, bearer)).json();
    assert.deepEqual(queued.filter(event => event.messageId === 'IN-DM' || event.messageId === 'IN-GROUP'), []);
    assert.equal((await bridge.request('POST', '/send', { chatId: OTHER, message: 'hi' }, bearer)).status, 200);
  } finally {
    await bridge.stop();
  }
});
