// api/telegram.js — Telegram webhook for the legal-news bot (CommonJS, no deps).
//
// Purpose: give an INSTANT response when a user taps "Make AI Video" (or sends
// /vtest, /news, /search). Telegram pushes each update here the moment it happens;
// we immediately post a status message, then hand the heavy work to GitHub Actions
// by writing a file under jobs/ in the bot repo and triggering a workflow_dispatch.
// The Actions run reads it and edits the same progress message as it goes.
//
// Env vars needed on Vercel:
//   TELEGRAMBOTTOKEN  — the bot token (same value as the GitHub secret)
//   BOT_GH_TOKEN      — a GitHub fine-grained PAT for Nairb-35/new-legal-bot with
//                       Contents: read/write AND Actions: read/write
//   BOT_REPO          — optional, defaults to "Nairb-35/new-legal-bot"

const TG = process.env.TELEGRAMBOTTOKEN;
const GH = process.env.BOT_GH_TOKEN;
const REPO = process.env.BOT_REPO || 'Nairb-35/new-legal-bot';
const VIDEO_CHAT = process.env.VIDEO_CHAT_ID;   // if set, finished videos go to THIS chat, not the news group
const VIDEO_TOPIC = process.env.VIDEO_TOPIC_ID; // if set, videos go to this forum topic (thread) within the chat
const HOME_CHAT = '-1004348673663';             // the news group, if newscfg.json cannot be read
const { randomUUID } = require('node:crypto');
const { setupParliament } = require('../lib/parliament');
const { deriveWebhookSecret, verifyTelegramWebhook } = require('../lib/telegram-auth');

async function tg(method, body) {
  const r = await fetch(`https://api.telegram.org/bot${TG}/${method}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  return r.json().catch(() => ({}));
}

// Saved General topic id 1 is addressed by omitting message_thread_id.
const inTopic = (thread) => (thread && Number(thread) !== 1 ? { message_thread_id: thread } : {});
const escapeHtml = (text) => String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const say = (chat, thread, text) => tg('sendMessage', { chat_id: chat, ...inTopic(thread), text });

const ghHeaders = {
  authorization: `Bearer ${GH}`, accept: 'application/vnd.github+json',
  'user-agent': 'lawbot', 'content-type': 'application/json',
};
async function ghPut(path, obj, message) {
  const url = `https://api.github.com/repos/${REPO}/contents/${path}`;
  const content = Buffer.from(typeof obj === 'string' ? obj : JSON.stringify(obj)).toString('base64');
  let result;
  for (let attempt = 0; attempt < 3; attempt++) {
    let sha;
    try { const g = await fetch(url + '?ref=main', { headers: ghHeaders }); if (g.ok) sha = (await g.json()).sha; } catch (e) {}
    const body = { message, content, branch: 'main' };
    if (sha) body.sha = sha;
    result = await fetch(url, { method: 'PUT', headers: ghHeaders, body: JSON.stringify(body) });
    if (result.status !== 409) break;   // 409: another commit landed first, so try again
  }
  return result;
}
async function ghDispatch() {
  return fetch(`https://api.github.com/repos/${REPO}/actions/workflows/run_bot.yml/dispatches`, {
    method: 'POST', headers: ghHeaders, body: JSON.stringify({ ref: 'main' }),
  });
}
async function ghGetJson(path) {
  try {
    const g = await fetch(`https://api.github.com/repos/${REPO}/contents/${path}?ref=main`, { headers: ghHeaders });
    if (g.ok) { const j = await g.json(); return JSON.parse(Buffer.from(j.content, 'base64').toString('utf-8')); }
  } catch (e) {}
  return null;
}
async function ghDelete(path) {
  try {
    const url = `https://api.github.com/repos/${REPO}/contents/${path}`;
    const g = await fetch(url + '?ref=main', { headers: ghHeaders });
    if (!g.ok) return;
    const sha = (await g.json()).sha;
    await fetch(url, { method: 'DELETE', headers: ghHeaders, body: JSON.stringify({ message: 'rm ' + path, sha, branch: 'main' }) });
  } catch (e) {}
}

// One file per job, so a second request cannot overwrite one that is still waiting.
async function queueJob(job, message) {
  try {
    const put = await ghPut(`jobs/${job.ts}-${randomUUID().slice(0, 8)}.json`, job, message);
    if (!put.ok) { console.error('could not queue job:', put.status); return false; }
    const run = await ghDispatch();
    // The scheduled run still picks the job up if this immediate trigger fails.
    if (!run.ok) console.error('could not trigger the workflow:', run.status);
    return true;
  } catch (e) {
    console.error('could not queue job:', e && e.message);
    return false;
  }
}

const QUEUE_FAILED = '⚠️ I couldn\'t queue that just now. Please try again in a minute.';

async function saveSetting(chat, thread, path, value, message) {
  const put = await ghPut(path, value, message);
  if (put.ok) return true;
  console.error('could not save', path, put.status);
  await say(chat, thread, '⚠️ I couldn\'t save that setting. Please try again in a minute.');
  return false;
}

async function newsChatId() {
  const cfg = await ghGetJson('newscfg.json');
  return String((cfg && cfg.chat_id) || HOME_CHAT);
}

// `source` is a message or a button tap: whatever carries the sender.
async function isGroupAdmin(home, source) {
  if (source.sender_chat && String(source.sender_chat.id) === home) return true;   // anonymous admin
  const user = source.from && source.from.id;
  if (!user) return false;
  const r = await tg('getChatMember', { chat_id: home, user_id: user });
  return Boolean(r && r.ok && r.result && ['creator', 'administrator'].includes(r.result.status));
}

// Everyday commands work for anyone in the news group (or in a chat an admin chose
// for videos); anywhere else, only for the group's admins. Otherwise any stranger
// who found the bot could use it.
async function mayUse(chat, source) {
  const home = await newsChatId();
  if (String(chat) === home) return true;
  for (const file of ['videocfg.json', 'explaincfg.json', 'prepcfg.json']) {
    const cfg = await ghGetJson(file);
    if (cfg && String(cfg.chat_id) === String(chat)) return true;
  }
  return isGroupAdmin(home, source);
}

const ADMIN_COMMANDS = ['/setupvideos', '/setvideos', '/setupexplainers', '/setupprep', '/setprep',
  '/setupnews', '/setupparliament', '/setparliament', '/hidegeneral', '/toon', '/voice', '/resetnews'];
const MEMBER_COMMANDS = ['/vtest', '/explain', '/prep', '/news', '/search'];

async function ghPatchNewsConfig(chat, patch, expected = {}) {
  const url = `https://api.github.com/repos/${REPO}/contents/newscfg.json`;
  for (let attempt = 0; attempt < 4; attempt++) {
    const get = await fetch(url + '?ref=main', { headers: ghHeaders });
    if (!get.ok) throw new Error('Could not read the saved news destinations.');
    const current = await get.json();
    const cfg = JSON.parse(Buffer.from(current.content, 'base64').toString('utf8'));
    if (String(cfg.chat_id) !== String(chat)) throw new Error('The configured news group changed.');
    for (const [key, value] of Object.entries(expected)) {
      if (JSON.stringify(cfg[key] ?? null) !== JSON.stringify(value ?? null)) {
        throw new Error('Parliament setup changed concurrently; wait before retrying.');
      }
    }
    const next = { ...cfg, ...patch };
    const put = await fetch(url, { method: 'PUT', headers: ghHeaders, body: JSON.stringify({
      message: 'configure Parliament topics', branch: 'main', sha: current.sha,
      content: Buffer.from(JSON.stringify(next)).toString('base64'),
    }) });
    if (put.ok) return next;
    if (put.status !== 409) throw new Error('Could not save the Parliament destination.');
  }
  throw new Error('News settings changed concurrently; retry the setup.');
}

// Reserve a monotonically increasing ID for each video. The ID is persisted in
// GitHub, so it survives Vercel deployments and separate Actions runners. The
// renderer uses it to build a distinct crop, direction, motion path and colour
// treatment for every background without a paid image-generation service.
async function claimBackgroundSequence() {
  const path = 'background_state.json';
  const url = `https://api.github.com/repos/${REPO}/contents/${path}`;
  for (let attempt = 0; attempt < 4; attempt++) {
    let sha, state = {};
    try {
      const g = await fetch(url + '?ref=main', { headers: ghHeaders });
      if (g.ok) {
        const j = await g.json();
        sha = j.sha;
        state = JSON.parse(Buffer.from(j.content, 'base64').toString('utf-8')) || {};
      }
    } catch (e) {}
    const sequence = Math.max(1, Number(state.next_sequence) || 1);
    const avoid_sources = Array.isArray(state.last_sources) ? state.last_sources.slice(0, 10) : [];
    const next = {
      next_sequence: sequence + 1,
      last_issued_sequence: sequence,
      last_completed_sequence: Number(state.last_completed_sequence) || 0,
      last_sources: avoid_sources,
      updated_at: new Date().toISOString(),
    };
    const body = {
      message: 'reserve background sequence',
      content: Buffer.from(JSON.stringify(next)).toString('base64'),
      branch: 'main',
    };
    if (sha) body.sha = sha;
    try {
      const put = await fetch(url, { method: 'PUT', headers: ghHeaders, body: JSON.stringify(body) });
      if (put.ok) return { sequence, avoid_sources };
    } catch (e) {}
  }
  // A timestamp is still unique if GitHub is temporarily unavailable. It is
  // deliberately not random, so a rendered video remains reproducible.
  return { sequence: Date.now(), avoid_sources: [] };
}
// Pause+Cancel controls under the progress message (Pause flips to Resume when paused).
function ctrlKb(pmid, paused) {
  return { inline_keyboard: [[
    paused ? { text: '▶️ Resume', callback_data: 'r:' + pmid } : { text: '⏸ Pause', callback_data: 'p:' + pmid },
    { text: '✖ Cancel', callback_data: 'x:' + pmid },
  ]] };
}

// De-duplicate double taps and Telegram's webhook retries, which caused two renders
// per tap. Recently handled commands and video taps are remembered in seen.json.
async function alreadyHandled(key) {
  // De-dupe by a semantic key (same button + action) within a time window, with
  // optimistic-concurrency retry: the GitHub PUT carries the file sha, so if two
  // near-simultaneous calls race, the loser gets a 409, re-reads, and sees the
  // winner already claimed the key -> it skips. Stops ANY double-fire per tap.
  if (!key) return false;
  const url = `https://api.github.com/repos/${REPO}/contents/seen.json`;
  for (let attempt = 0; attempt < 3; attempt++) {
    let sha, list = [];
    try {
      const g = await fetch(url + '?ref=main', { headers: ghHeaders });
      if (g.ok) { const j = await g.json(); sha = j.sha; list = JSON.parse(Buffer.from(j.content, 'base64').toString('utf-8')); }
    } catch (e) {}
    const now = Date.now();
    list = (Array.isArray(list) ? list : []).filter((e) => Array.isArray(e) && (now - e[1]) < 600000);
    if (list.some((e) => e[0] === key && (now - e[1]) < 180000)) return true;   // same tap within 3 min → skip
    list.push([key, now]); if (list.length > 60) list = list.slice(-60);
    const body = { message: 'seen', content: Buffer.from(JSON.stringify(list)).toString('base64'), branch: 'main' };
    if (sha) body.sha = sha;
    let put;
    try { put = await fetch(url, { method: 'PUT', headers: ghHeaders, body: JSON.stringify(body) }); } catch (e) {}
    if (put && put.ok) return false;    // we claimed the key -> proceed
    // otherwise a concurrent write won (409) — loop and re-check; likely we'll now see the key
  }
  return false;
}

const PROG0 = '🎬 <b>Making AI video…</b>\n\n░░░░░░░░░░  0%\n<i>Queued — starting…</i>';

// Post the progress message, add its buttons, then queue the job described by `extra`.
async function startRender(target, thread, reply, text, extra) {
  const msg = { chat_id: target, text, parse_mode: 'HTML', ...inTopic(thread) };
  if (reply) msg.reply_to_message_id = reply;
  const sent = await tg('sendMessage', msg);
  const pmid = sent.result && sent.result.message_id;
  if (pmid) {
    await tg('editMessageReplyMarkup', { chat_id: target, message_id: pmid, reply_markup: ctrlKb(pmid, false) });
  }
  const ts = Math.floor(Date.now() / 1000);
  const background = await claimBackgroundSequence();
  const queued = await queueJob({ ...extra, chat_id: target, message_thread_id: thread || null,
    progress_msg_id: pmid, reply_to: reply || null, background_sequence: background.sequence,
    avoid_backgrounds: background.avoid_sources, ts }, `queue ${extra.type} job`);
  if (queued) return;
  if (pmid) await tg('editMessageText', { chat_id: target, message_id: pmid, text: QUEUE_FAILED });
  else await say(target, thread, QUEUE_FAILED);
}

async function startVideo(chat, replyTo, pageId, isVtest) {
  const cfg = await ghGetJson('videocfg.json');      // set by /setvideos in the chat/topic you want
  const target = (cfg && cfg.chat_id) || VIDEO_CHAT || chat;
  const thread = (cfg && cfg.thread_id) || (VIDEO_TOPIC ? Number(VIDEO_TOPIC) : undefined);
  const sameChat = String(target) === String(chat);
  const reply = (thread || !sameChat) ? undefined : replyTo;     // topic/cross-chat replaces reply-threading
  await startRender(target, thread, reply, PROG0,
    isVtest ? { type: 'vtest' } : { type: 'render', page_id: pageId });
}

async function startExplain(chat, replyTo, topic) {
  const cfg = await ghGetJson('explaincfg.json');     // set by /setupexplainers
  const target = (cfg && cfg.chat_id) || chat;
  const thread = (cfg && cfg.thread_id) || undefined;
  const sameChat = String(target) === String(chat);
  const reply = (thread || !sameChat) ? undefined : replyTo;
  const text = '📚 <b>Making explainer:</b> ' + escapeHtml(topic.slice(0, 60)) +
    '\n\n░░░░░░░░░░  0%\n<i>Writing an accurate script…</i>';
  await startRender(target, thread, reply, text, { type: 'explain', topic });
}

async function startPrep(chat, replyTo, topic, fallbackThread) {
  const cfg = await ghGetJson('prepcfg.json');        // set by /setupprep or /setprep
  const target = (cfg && cfg.chat_id) || chat;
  const thread = (cfg && cfg.thread_id) || (String(target) === String(chat) ? fallbackThread : undefined);
  const sameChat = String(target) === String(chat);
  const reply = (thread || !sameChat) ? undefined : replyTo;
  const msg = {
    chat_id: target,
    text: '🎓 <b>Building law & interview prep:</b> ' + escapeHtml(topic.slice(0, 120)) + '\n<i>Working on it…</i>',
    parse_mode: 'HTML',
    ...inTopic(thread),
  };
  if (reply) msg.reply_to_message_id = reply;
  const sent = await tg('sendMessage', msg);
  const pmid = sent.result && sent.result.message_id;
  const queued = await queueJob({
    type: 'prep',
    topic,
    chat_id: target,
    message_thread_id: inTopic(thread).message_thread_id || null,
    progress_msg_id: pmid || null,
    reply_to: reply || null,
    ts: Math.floor(Date.now() / 1000),
  }, 'prep job');
  if (queued) return;
  if (pmid) await tg('editMessageText', { chat_id: target, message_id: pmid, text: QUEUE_FAILED });
  else await say(target, thread, QUEUE_FAILED);
}

async function handleButton(cq) {
  const data = cq.data || '';
  const chat = cq.message && cq.message.chat && cq.message.chat.id;
  const cmid = cq.message && cq.message.message_id;
  const video = /^v:([0-9a-f]{32})$/i.exec(data);
  const control = /^([pxr]):(\d{1,20})$/.exec(data);
  const answer = (text) => tg('answerCallbackQuery', { callback_query_id: cq.id, text });
  if (!chat || !(video || control)) { await answer(''); return; }
  if (!(await mayUse(chat, cq))) { await answer('Only members of the news group can do that.'); return; }
  if (video) {
    if (await alreadyHandled(`cb:${chat}:${cmid}:${data}`)) { await answer('🎬 Already working on that one…'); return; }
    await answer('🎬 Starting…');
    await startVideo(chat, cmid, video[1], false);
    return;
  }
  const [, action, pmid] = control;
  await answer(action === 'x' ? 'Cancelling…' : action === 'p' ? '⏸ Paused' : '▶️ Resuming…');
  if (action === 'x') {
    await ghPut(`cancel_${pmid}.flag`, '1', 'cancel');
    await tg('editMessageText', { chat_id: chat, message_id: Number(pmid), text: '❌ <b>Cancelling…</b>', parse_mode: 'HTML' });
  } else if (action === 'p') {
    await ghPut(`pause_${pmid}.flag`, '1', 'pause');
    await tg('editMessageReplyMarkup', { chat_id: chat, message_id: Number(pmid), reply_markup: ctrlKb(pmid, true) });
  } else {
    await ghDelete(`pause_${pmid}.flag`);
    await tg('editMessageReplyMarkup', { chat_id: chat, message_id: Number(pmid), reply_markup: ctrlKb(pmid, false) });
  }
}

async function handleCommand(msg) {
  const text = String(msg.text || '').trim();
  const chat = msg.chat && msg.chat.id;
  if (!chat || !text.startsWith('/')) return;   // ordinary chat is ignored and costs nothing
  const words = text.split(/\s+/);
  const command = words[0].toLowerCase().split('@')[0];
  const arg = (words[1] || '').toLowerCase();
  const rest = text.slice(words[0].length).trim();
  const tid = msg.message_thread_id;

  if (ADMIN_COMMANDS.includes(command) && !(await isGroupAdmin(await newsChatId(), msg))) {
    await say(chat, tid, 'Only an admin of the news group can do that.');
    return;
  }
  if (MEMBER_COMMANDS.includes(command) && !(await mayUse(chat, msg))) {
    await say(chat, tid, 'This works inside the news group.');
    return;
  }
  const actions = [...ADMIN_COMMANDS, ...MEMBER_COMMANDS];
  if (![...actions, '/help', '/start', '/id'].includes(command)) return;
  // Only commands that change something need de-duplicating (each check is a commit).
  if (actions.includes(command) && await alreadyHandled(`msg:${chat}:${tid || ''}:${text.toLowerCase()}`)) return;

  if (command === '/vtest') {
    await startVideo(chat, msg.message_id, null, true);
  } else if (command === '/setupvideos') {
    // Bot creates its own "AI Videos" forum topic and routes videos there.
    const r = await tg('createForumTopic', { chat_id: chat, name: '🎬 AI Videos' });
    if (r && r.ok && r.result && r.result.message_thread_id) {
      const topic = r.result.message_thread_id;
      if (await saveSetting(chat, tid, 'videocfg.json', { chat_id: chat, thread_id: topic }, 'set video destination (auto topic)')) {
        await tg('sendMessage', { chat_id: chat, message_thread_id: topic, text: '✅ Created this "🎬 AI Videos" topic — your AI videos will now be posted here. Tap 🎥 Make AI Video on any news post to try it.' });
      }
    } else {
      const desc = (r && r.description) || 'unknown error';
      await say(chat, tid, '⚠️ Couldn\'t create the topic: ' + desc + '\n\nTwo things must be true first:\n1) This group has Topics turned ON (group → Edit → Topics).\n2) I am an admin here with the Manage Topics permission.\n\nFix those, then send /setupvideos again.');
    }
  } else if (command === '/setvideos') {
    if (arg === 'off' || arg === 'reset') {
      if (await saveSetting(chat, tid, 'videocfg.json', {}, 'clear video destination')) {
        await say(chat, tid, '↩️ AI videos will post back in the news group.');
      }
    } else if (await saveSetting(chat, tid, 'videocfg.json', { chat_id: chat, thread_id: tid || null }, 'set video destination')) {
      await say(chat, tid, '✅ Done — AI videos will now be posted ' + (tid ? 'in THIS topic' : 'in THIS chat') + '.\nTap 🎥 Make AI Video on a news post to try it.');
    }
  } else if (command === '/setupexplainers') {
    const r = await tg('createForumTopic', { chat_id: chat, name: '📚 Law Explainers' });
    if (r && r.ok && r.result && r.result.message_thread_id) {
      const topic = r.result.message_thread_id;
      if (await saveSetting(chat, tid, 'explaincfg.json', { chat_id: chat, thread_id: topic }, 'set explainer destination')) {
        await tg('sendMessage', { chat_id: chat, message_thread_id: topic, text: '✅ Created this "📚 Law Explainers" topic.\nSend  /explain <topic>  (e.g. /explain thin skull rule) and the explainer video appears here.' });
      }
    } else {
      const desc = (r && r.description) || 'unknown error';
      await say(chat, tid, '⚠️ Couldn\'t create the topic: ' + desc + '\nMake sure Topics is ON and I am an admin with Manage Topics, then retry /setupexplainers.');
    }
  } else if (command === '/setupprep') {
    const r = await tg('createForumTopic', { chat_id: chat, name: '🎓 Law & Interview Prep' });
    if (r && r.ok && r.result && r.result.message_thread_id) {
      const topic = r.result.message_thread_id;
      if (await saveSetting(chat, tid, 'prepcfg.json', { chat_id: chat, thread_id: topic }, 'set law prep destination')) {
        await tg('sendMessage', { chat_id: chat, message_thread_id: topic, text: '✅ Created this "🎓 Law & Interview Prep" topic.\nSend  /prep <topic or headline>  here (or reply /prep to any news post) for an on-demand law-student & interview brief.' });
      }
    } else {
      const desc = (r && r.description) || 'unknown error';
      await say(chat, tid, '⚠️ Couldn\'t create the topic: ' + desc + '\nMake sure Topics is ON and I am an admin with Manage Topics, then retry /setupprep.');
    }
  } else if (command === '/setprep') {
    if (arg === 'off' || arg === 'reset') {
      if (await saveSetting(chat, tid, 'prepcfg.json', {}, 'clear law prep destination')) {
        await say(chat, tid, '↩️ /prep will now reply wherever you run it.');
      }
    } else if (await saveSetting(chat, tid, 'prepcfg.json', { chat_id: chat, thread_id: tid || null }, 'set law prep destination')) {
      await say(chat, tid, '✅ Done — /prep briefs will now be posted ' + (tid ? 'in THIS topic' : 'in THIS chat') + '.');
    }
  } else if (command === '/setupparliament' || command === '/setparliament') {
    const adoptSection = command === '/setparliament'
      ? ({ negara: 'dewan_negara', rakyat: 'dewan_rakyat' }[arg] || 'invalid') : undefined;
    await setupParliament({
      message: msg, tg, loadConfig: () => ghGetJson('newscfg.json'),
      savePatch: (patch, expected) => ghPatchNewsConfig(chat, patch, expected), adoptSection,
    });
  } else if (command === '/setupnews') {
    // Idempotently create and remember separate destinations for the two
    // news feeds. Saving after each creation prevents duplicate topics if
    // Telegram or GitHub briefly fails halfway through setup.
    const cfg = (await ghGetJson('newscfg.json')) || {};
    const specs = [
      ['local_thread_id', '🇲🇾 Local News'],
      ['international_thread_id', '🌍 International News'],
    ];
    let failed = null;
    for (const [key, name] of specs) {
      if (cfg[key]) continue;
      const r = await tg('createForumTopic', { chat_id: chat, name });
      if (!(r && r.ok && r.result && r.result.message_thread_id)) {
        failed = (r && r.description) || 'unknown error';
        break;
      }
      cfg.chat_id = chat;
      cfg[key] = r.result.message_thread_id;
      if (!(await saveSetting(chat, tid, 'newscfg.json', cfg, 'set news topic destination'))) return;
    }
    if (!failed && cfg.local_thread_id && cfg.international_thread_id) {
      await tg('sendMessage', { chat_id: chat, message_thread_id: cfg.local_thread_id,
        text: '✅ Malaysian legal news will be posted here.' });
      await tg('sendMessage', { chat_id: chat, message_thread_id: cfg.international_thread_id,
        text: '✅ International legal news will be posted here.' });
    } else {
      await say(chat, tid, '⚠️ Couldn\'t finish setting up the news topics: ' + failed + '\nMake sure I am an admin with Manage Topics, then send /setupnews again.');
    }
  } else if (command === '/hidegeneral') {
    const cfg = (await ghGetJson('newscfg.json')) || {};
    const destination = cfg.local_thread_id || tid;
    if (Number(cfg.dewan_rakyat_thread_id) === 1) {
      await say(chat, destination, 'General is now your 🏛 Dewan Rakyat topic, so I won\'t hide it: Parliament news would disappear with it.');
      return;
    }
    // Telegram does not allow deleting its built-in General topic. Hiding
    // is the supported equivalent and preserves its history for recovery.
    const r = await tg('hideGeneralForumTopic', { chat_id: chat });
    if (r && r.ok) {
      await say(chat, destination, '✅ General is hidden. New articles continue in Local News and International News.');
    } else {
      await say(chat, destination, '⚠️ Couldn\'t hide General: ' + ((r && r.description) || 'unknown error'));
    }
  } else if (command === '/explain') {
    if (!rest) await say(chat, tid, 'Add a topic, e.g.  /explain thin skull rule');
    else await startExplain(chat, msg.message_id, rest.slice(0, 300));
  } else if (command === '/prep') {
    const replied = msg.reply_to_message && (msg.reply_to_message.text || msg.reply_to_message.caption || '');
    const topic = rest || String(replied).trim().split('\n')[0].trim();
    if (!topic) {
      await say(chat, tid, 'Add a topic or reply to a news post with /prep, e.g.  /prep RON95 subsidy legal basis');
    } else {
      await startPrep(chat, msg.message_id, topic.slice(0, 500), tid);
    }
  } else if (command === '/resetnews') {
    if (arg !== 'confirm') {
      await say(chat, tid, '⚠️ This will delete & recreate Local News and International News topics (clearing old messages) and archive all old Notion news pages.\n\nSend  /resetnews confirm  to proceed.');
    } else {
      await say(chat, tid, '🧹 Resetting Local & International news topics and archiving old Notion data… This takes about a minute.');
      const queued = await queueJob({
        type: 'resetnews',
        chat_id: chat,
        message_thread_id: tid || null,
        ts: Math.floor(Date.now() / 1000),
      }, 'resetnews job');
      if (!queued) await say(chat, tid, QUEUE_FAILED);
    }
  } else if (command === '/toon') {
    if (arg === 'on') {
      if (await saveSetting(chat, tid, 'toon.json', { on: true }, 'toon on')) {
        await say(chat, tid, '🎨 Cartoon style ON — new videos use the kampung doodle backgrounds.');
      }
    } else if (arg === 'off') {
      if (await saveSetting(chat, tid, 'toon.json', { on: false }, 'toon off')) {
        await say(chat, tid, '🎬 Cartoon style OFF — new videos use real stock footage.');
      }
    } else {
      await say(chat, tid, 'Usage:\n/toon on — kampung cartoon backgrounds\n/toon off — real stock footage');
    }
  } else if (command === '/voice') {
    const allowed = {
      sg: 'SG/MY English (male — Wayne)',
      sg_f: 'SG/MY English (female — Luna)',
      bm: 'Bahasa Malaysia (male — Osman)',
      bm_f: 'Bahasa Malaysia (female — Yasmin)',
      us: 'US English (male — Andrew)',
    };
    if (allowed[arg]) {
      if (await saveSetting(chat, tid, 'voicecfg.json', { voice: arg }, `set video voice ${arg}`)) {
        await say(chat, tid, `🎙 Video voice set to ${allowed[arg]}.`);
      }
    } else {
      await say(chat, tid, 'Usage: /voice <option>\n' + Object.entries(allowed).map(([k, v]) => `/voice ${k} — ${v}`).join('\n'));
    }
  } else if (command === '/news') {
    const cfg = await ghGetJson('newscfg.json');
    const statusThread = tid || (cfg && String(cfg.chat_id) === String(chat) ? cfg.local_thread_id : undefined);
    await say(chat, statusThread, '🔍 Checking for the latest legal news…');
    const queued = await queueJob({ type: 'news', chat_id: chat,
      message_thread_id: inTopic(statusThread).message_thread_id || null,
      ts: Math.floor(Date.now() / 1000) }, 'news job');
    if (!queued) await say(chat, statusThread, QUEUE_FAILED);
  } else if (command === '/search') {
    if (!rest) {
      await say(chat, tid, 'Add a date, e.g.  /search 2026-07-15  or  /search 15 July 2026');
      return;
    }
    await say(chat, tid, '🔎 Searching the archive. Results arrive in a minute or two…');
    const queued = await queueJob({ type: 'search', query: rest.slice(0, 40), chat_id: chat,
      message_thread_id: tid || null, ts: Math.floor(Date.now() / 1000) }, 'search job');
    if (!queued) await say(chat, tid, QUEUE_FAILED);
  } else if (command === '/help' || command === '/start') {
    await say(chat, tid, '⚖️ Legal & Politics News Bot\n/news — latest high-impact news now\n/prep <topic> — on-demand law & interview prep brief (or reply /prep to any news post)\n/search 2026-07-15 — news saved on a date\n/explain <topic> — explainer video\n/vtest — test the AI video maker\n\nAdmins only:\n/setupnews — split local and international news into topics\n/setupprep, /setprep — dedicated topic for on-demand law & interview prep\n/setupparliament — separate Dewan Negara and Dewan Rakyat, with RTM links\n/setupvideos, /setupexplainers — topics for the videos\n/setvideos — post videos in this chat or topic\n/resetnews confirm — wipe old Local/International news & archive old Notion pages\n/toon on|off — cartoon vs real-footage style\n/voice sg|sg_f|bm|bm_f|us — choose video voiceover\n/hidegeneral — hide the built-in General topic');
  } else if (command === '/id') {
    await say(chat, tid, '🆔 chat: ' + chat + (tid ? '\n📌 topic: ' + tid : '\n(no topic — send /id inside the Videos topic)'));
  }
}

function readRaw(req) {
  return new Promise((resolve) => { let d = ''; req.on('data', (c) => (d += c)); req.on('end', () => resolve(d)); });
}

module.exports = async (req, res) => {
  if (req.method !== 'POST') {
    // Idempotent registration to this bot's fixed production destination.
    // Never accept a caller-controlled Host as the webhook destination.
    try {
      const q = new URL(req.url || '/', 'https://new-legal-bot.vercel.app').searchParams;
      if (q.get('setup') === '1') {
        const secret = deriveWebhookSecret(TG);
        if (!secret) { res.status(503).json({ ok: false }); return; }
        const r = await tg('setWebhook', {
          url: 'https://new-legal-bot.vercel.app/api/telegram', secret_token: secret,
        });
        res.status(200).json(r); return;
      }
    } catch (e) {}
    res.status(200).send('ok'); return;
  }
  // Telegram registration has been verified; authenticate every update before
  // reading its body or making any Telegram/GitHub changes.
  if (!verifyTelegramWebhook(req.headers, TG)) {
    res.status(401).json({ ok: false }); return;
  }
  let u = req.body;
  if (!u || typeof u !== 'object') { try { u = JSON.parse(await readRaw(req)); } catch (e) { u = {}; } }
  try {
    if (u.callback_query) await handleButton(u.callback_query);
    else if (u.message) await handleCommand(u.message);
  } catch (e) {
    // Still answer 200, or Telegram would keep re-sending the same update.
    console.error('webhook error:', (e && e.stack) || e);
  }
  res.status(200).send('ok');
};
