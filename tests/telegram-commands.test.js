const test = require('node:test');
const assert = require('node:assert/strict');
const { deriveWebhookSecret } = require('../lib/telegram-auth');

const token = 'test-only-bot-token';
process.env.TELEGRAMBOTTOKEN = token;
const handler = require('../api/telegram');

const GROUP = -1004348673663;
const originalFetch = global.fetch;
test.afterEach(() => { global.fetch = originalFetch; });

// A fake Telegram + GitHub. `admins` are user ids; `files` is the repo content.
function fakeServices({ admins = [], files = {}, failPut = () => false } = {}) {
  const calls = { telegram: [], puts: [], dispatches: 0, requests: 0 };
  const store = { 'newscfg.json': { chat_id: GROUP, local_thread_id: 2027, dewan_rakyat_thread_id: 1 }, ...files };
  const respond = (status, body) => ({ ok: status < 300, status, json: async () => body });
  global.fetch = async (url, options = {}) => {
    calls.requests += 1;
    const body = options.body ? JSON.parse(options.body) : {};
    if (url.includes('api.telegram.org')) {
      const method = url.split('/').pop();
      calls.telegram.push({ method, ...body });
      if (method === 'getChatMember') {
        return respond(200, { ok: true, result: { status: admins.includes(body.user_id) ? 'administrator' : 'member' } });
      }
      return respond(200, { ok: true, result: { message_id: 500 } });
    }
    if (url.endsWith('/dispatches')) { calls.dispatches += 1; return respond(204, {}); }
    const path = url.split('/contents/')[1].split('?')[0];
    if (options.method === 'PUT') {
      if (failPut(path)) return respond(500, {});
      const content = Buffer.from(body.content, 'base64').toString('utf8');
      store[path] = JSON.parse(content);
      calls.puts.push({ path, value: store[path] });
      return respond(200, {});
    }
    return path in store
      ? respond(200, { sha: 'sha', content: Buffer.from(JSON.stringify(store[path])).toString('base64') })
      : respond(404, {});
  };
  return calls;
}

async function send(update) {
  const res = { status() { return this; }, json() {}, send() {} };
  await handler({ method: 'POST', headers: { 'x-telegram-bot-api-secret-token': deriveWebhookSecret(token) }, body: update }, res);
}

const message = (text, { chat = GROUP, from = 7, thread } = {}) => ({
  message: { message_id: 10, text, chat: { id: chat, type: 'supergroup' }, from: { id: from }, message_thread_id: thread },
});
const jobs = (calls) => calls.puts.filter((p) => p.path.startsWith('jobs/'));
const replies = (calls) => calls.telegram.filter((c) => c.method === 'sendMessage').map((c) => c.text);

test('a stranger cannot redirect videos or use the bot from a private chat', async () => {
  for (const text of ['/setvideos', '/setupparliament', '/toon on', '/explain anything', '/news',
    '/search 2026-12-08', '/vtest']) {
    const calls = fakeServices();
    await send(message(text, { chat: 999, from: 999 }));
    assert.deepEqual(calls.puts, [], text);
    assert.equal(calls.dispatches, 0, text);
    assert.equal(replies(calls).length, 1, text);
  }
});

test('group members cannot change settings but admins can, with a @botname suffix', async () => {
  let calls = fakeServices({ admins: [1] });
  await send(message('/toon@SomeLawBot on', { from: 7 }));
  assert.ok(!calls.puts.some((p) => p.path === 'toon.json'));
  assert.match(replies(calls)[0], /admin/);
  calls = fakeServices({ admins: [1] });
  await send(message('/toon@SomeLawBot on', { from: 1 }));
  assert.deepEqual(calls.puts.find((p) => p.path === 'toon.json').value, { on: true });
});

test('/search queues a job that remembers the topic it was asked in', async () => {
  const calls = fakeServices();
  await send(message('/search 15 July 2026', { thread: 2027 }));
  const [job] = jobs(calls);
  assert.equal(job.value.type, 'search');
  assert.equal(job.value.query, '15 July 2026');
  assert.equal(job.value.message_thread_id, 2027);
  assert.equal(calls.dispatches, 1);
});

test('two requests get two job files instead of overwriting each other', async () => {
  const calls = fakeServices();
  await send(message('/explain thin skull rule'));
  await send(message('/explain caveat emptor'));
  const queued = jobs(calls);
  assert.equal(new Set(queued.map((j) => j.path)).size, 2);
  assert.deepEqual(queued.map((j) => j.value.topic), ['thin skull rule', 'caveat emptor']);
});

test('an explainer topic containing HTML characters is escaped', async () => {
  const calls = fakeServices();
  await send(message('/explain <b>mens rea & actus reus'));
  assert.match(replies(calls)[0], /&lt;b&gt;mens rea &amp; actus reus/);
});

test('ordinary chat messages cost no requests and no commits', async () => {
  const calls = fakeServices();
  await send(message('good morning everyone'));
  await send(message('/unknowncommand'));
  assert.equal(calls.requests, 0);
});

test('/help is answered without writing to the repository', async () => {
  const calls = fakeServices();
  await send(message('/help'));
  assert.match(replies(calls)[0], /\/search/);
  assert.deepEqual(calls.puts, []);
});

test('video buttons work for members, once per tap, and bad button data is ignored', async () => {
  const calls = fakeServices();
  const tap = (data) => ({ callback_query: { id: 'q', data, from: { id: 7 }, message: { message_id: 3, chat: { id: GROUP } } } });
  const page = 'v:0123456789abcdef0123456789abcdef';
  await send(tap(page));
  await send(tap(page));
  assert.equal(jobs(calls).length, 1);
  assert.equal(calls.telegram.filter((c) => c.method === 'answerCallbackQuery').length, 2);
  const before = calls.puts.length;
  await send(tap('x:../../newscfg'));
  await send(tap('v:../secrets'));
  assert.equal(calls.puts.length, before);
});

test('a job that cannot be queued is reported to the user', async () => {
  const calls = fakeServices({ failPut: (path) => path.startsWith('jobs/') });
  const quiet = console.error;
  console.error = () => {};
  try {
    await send(message('/vtest'));
  } finally {
    console.error = quiet;
  }
  const edit = calls.telegram.find((c) => c.method === 'editMessageText');
  assert.match(edit.text, /couldn't queue/);
});

test('/hidegeneral refuses to hide the Dewan Rakyat topic', async () => {
  const calls = fakeServices({ admins: [1] });
  await send(message('/hidegeneral', { from: 1 }));
  assert.ok(!calls.telegram.some((c) => c.method === 'hideGeneralForumTopic'));
});

test('/setupprep is admin-only and saves prepcfg.json', async () => {
  let calls = fakeServices({ admins: [1] });
  await send(message('/setupprep', { from: 7 }));
  assert.ok(!calls.puts.some((p) => p.path === 'prepcfg.json'));
  calls = fakeServices({ admins: [1] });
  const origFetch = global.fetch;
  global.fetch = async (url, options = {}) => {
    if (url.includes('createForumTopic')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, result: { message_thread_id: 777 } }) };
    }
    return origFetch(url, options);
  };
  await send(message('/setupprep', { from: 1 }));
  assert.deepEqual(calls.puts.find((p) => p.path === 'prepcfg.json').value, { chat_id: GROUP, thread_id: 777 });
});

test('/prep queues a job in the prep topic and supports replying to a news post', async () => {
  const calls = fakeServices({ files: { 'prepcfg.json': { chat_id: GROUP, thread_id: 777 } } });
  await send(message('/prep RON95 subsidy legal basis', { thread: 2027 }));
  await send({
    message: {
      message_id: 11, text: '/prep', chat: { id: GROUP, type: 'supergroup' },
      from: { id: 7 }, message_thread_id: 2027,
      reply_to_message: { text: 'Parliament passes new digital law\nMore details...' },
    },
  });
  const queued = jobs(calls);
  assert.equal(queued.length, 2);
  assert.equal(queued[0].value.type, 'prep');
  assert.equal(queued[0].value.message_thread_id, 777);
  assert.equal(queued[1].value.topic, 'Parliament passes new digital law');
});

test('/resetnews requires admin and confirm before queueing', async () => {
  let calls = fakeServices({ admins: [1] });
  await send(message('/resetnews confirm', { from: 7 }));
  assert.equal(jobs(calls).length, 0);
  calls = fakeServices({ admins: [1] });
  await send(message('/resetnews', { from: 1 }));
  assert.equal(jobs(calls).length, 0);
  assert.match(replies(calls)[0], /\/resetnews confirm/);
  calls = fakeServices({ admins: [1] });
  await send(message('/resetnews confirm', { from: 1 }));
  assert.equal(jobs(calls).length, 1);
  assert.equal(jobs(calls)[0].value.type, 'resetnews');
});

test('/voice is admin-only, validates options, and saves voicecfg.json', async () => {
  let calls = fakeServices({ admins: [1] });
  await send(message('/voice sg', { from: 7 }));
  assert.ok(!calls.puts.some((p) => p.path === 'voicecfg.json'));
  calls = fakeServices({ admins: [1] });
  await send(message('/voice invalid', { from: 1 }));
  assert.ok(!calls.puts.some((p) => p.path === 'voicecfg.json'));
  assert.match(replies(calls)[0], /Usage: \/voice/);
  calls = fakeServices({ admins: [1] });
  await send(message('/voice sg_f', { from: 1 }));
  assert.deepEqual(calls.puts.find((p) => p.path === 'voicecfg.json').value, { voice: 'sg_f' });
});
