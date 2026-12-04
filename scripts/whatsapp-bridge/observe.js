// Observe mode: inbound fan-in for an external approval cockpit.
//
// In observe mode the bridge stays a *dumb transport*: it queues every
// inbound message from OTHER people (DMs and groups) and never queues the
// user's own messages. An external cockpit process (not the bridge, and not
// the gateway's auto-responding agent) consumes the queue, decides what needs
// a human decision, and is the ONLY thing that ever calls /send or /react.
// Nothing in the observe path auto-replies.
//
// Contrast with the other modes:
//   self-chat: only the user's own self-chat messages reach the queue.
//   bot:       only allowlisted senders reach the queue; the gateway agent
//              then auto-replies.
//   observe:   all senders' messages reach the queue; nothing auto-replies.

/**
 * Decide whether an inbound message should be queued in observe mode.
 * Pure function (no I/O) so it can be unit-tested without a live socket.
 *
 * @param {{fromMe: boolean, chatId: string}} msg
 * @returns {boolean} true → queue it; false → skip it
 */
export function observeShouldQueue({ fromMe, chatId } = {}) {
  if (fromMe) return false; // the user's own messages are not tickets
  // Skip status broadcasts (status@broadcast) — never actionable.
  if (chatId && String(chatId).includes('status')) return false;
  return true; // all other inbound (DMs + groups) fan in
}

// ---------------------------------------------------------------------------
// Observe-mode send guard
//
// Every route already requires the session bearer (HERMES_WHATSAPP_BRIDGE_TOKEN).
// In observe mode POST /send and POST /react additionally require the cockpit
// token in ``x-cockpit-token``, so a process that can read messages with the
// bearer still cannot transmit: only the cockpit, which holds the 0600 token
// file, can. Other modes are unchanged: self-chat/bot rely on /send for the
// gateway's own replies.
// ---------------------------------------------------------------------------

import { randomBytes, timingSafeEqual } from 'crypto';
import { readFileSync, writeFileSync, existsSync, mkdirSync, chmodSync } from 'fs';
import path from 'path';

/**
 * Decide whether a /send request is authorized. Pure (no I/O).
 *
 * @param {{mode: string, expectedToken: string|null, presentedToken: string|undefined}} req
 * @returns {boolean} true → allow the send; false → 403
 */
export function sendAuthorized({ mode, expectedToken, presentedToken } = {}) {
  if (mode !== 'observe') return true; // guard applies to observe mode only
  // Fail closed: no token provisioned, or none presented → locked.
  if (typeof expectedToken !== 'string' || expectedToken.length === 0) return false;
  if (typeof presentedToken !== 'string' || presentedToken.length === 0) return false;
  const a = Buffer.from(expectedToken);
  const b = Buffer.from(presentedToken);
  if (a.length !== b.length) return false;
  return timingSafeEqual(a, b);
}

/**
 * Load the cockpit send token from tokenPath, creating it (0600, 64 hex
 * chars) on first run. The cockpit reads the same file: possession of the
 * file IS the authorization (both run as the same service user).
 *
 * @param {string} tokenPath
 * @returns {string} the token
 */
export function loadOrCreateSendToken(tokenPath) {
  if (existsSync(tokenPath)) {
    return readFileSync(tokenPath, 'utf8').trim();
  }
  mkdirSync(path.dirname(tokenPath), { recursive: true });
  const token = randomBytes(32).toString('hex');
  writeFileSync(tokenPath, `${token}\n`, { mode: 0o600 });
  chmodSync(tokenPath, 0o600); // belt-and-braces if umask interfered
  return token;
}

/**
 * Validate a POST /react request payload. Pure (no I/O).
 *
 * @param {{chatId?: unknown, reaction?: unknown}} body
 * @returns {{ok: boolean, error?: string}}
 */
export function validateReactBody(body) {
  if (!body || typeof body !== 'object') {
    return { ok: false, error: 'chatId and reaction are required' };
  }
  if (typeof body.chatId !== 'string' || body.chatId.trim().length === 0) {
    return { ok: false, error: 'chatId and reaction are required' };
  }
  if (typeof body.reaction !== 'string') {
    return { ok: false, error: 'chatId and reaction are required' };
  }
  return { ok: true };
}

/**
 * Resolve the Baileys target message key for POST /react.
 * Prefers an explicit messageId (stored on the ticket at ingest) and falls
 * back to the chat's most recent inbound message key tracked by the bridge.
 *
 * @param {{chatId: string, messageId?: string|null, participant?: string|null, lastInboundKey?: object|null}} opts
 * @returns {object|null}
 */
export function resolveReactTarget({ chatId, messageId, participant, lastInboundKey } = {}) {
  if (!chatId || typeof chatId !== 'string') return null;
  if (typeof messageId === 'string' && messageId.trim().length > 0) {
    const key = { remoteJid: chatId, id: messageId.trim(), fromMe: false };
    if (typeof participant === 'string' && participant.trim().length > 0 && chatId.endsWith('@g.us')) {
      key.participant = participant.trim();
    }
    return key;
  }
  if (lastInboundKey && typeof lastInboundKey === 'object' && lastInboundKey.id) {
    return lastInboundKey;
  }
  return null;
}
