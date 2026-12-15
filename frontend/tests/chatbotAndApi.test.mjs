import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');
const require = createRequire(path.join(frontendRoot, 'package.json'));

const esbuild = require('esbuild');

async function loadApiModule() {
  const result = await esbuild.build({
    entryPoints: [path.join(frontendRoot, 'src', 'services', 'api.js')],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    define: { 'import.meta.env': '{}' },
    external: ['axios'],
  });

  const code = result.outputFiles[0].text;
  const mod = { exports: {} };
  const fn = new Function('require', 'module', 'exports', code);
  fn(require, mod, mod.exports);
  return mod.exports;
}

const { api } = await loadApiModule();

test('api.submitCode calls /api/coding/submit instead of /api/interview/submit', async () => {
  const origAdapter = api.client.defaults.adapter;
  let requestedUrl = null;
  api.client.defaults.adapter = async (config) => {
    requestedUrl = config.url;
    return {
      data: { success: true, clarity_score: 8, confidence_score: 8, feedback: 'Clean solution.' },
      status: 200,
      statusText: 'OK',
      headers: {},
      config,
    };
  };

  try {
    const out = await api.submitCode({ challenge_id: 'dsa_1', code: 'def f(): pass', action: 'submit' });
    assert.equal(requestedUrl, '/api/coding/submit');
    assert.equal(out.success, true);
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});

test('api.client propagates structured 503 ai_unavailable for chatbot calls', async () => {
  const origAdapter = api.client.defaults.adapter;
  api.client.defaults.adapter = async (config) => {
    const err = new Error('Request failed with status code 503');
    err.config = config;
    err.isAxiosError = true;
    err.response = {
      status: 503,
      statusText: 'Service Unavailable',
      headers: {},
      config,
      data: { error: 'AI support assistant is temporarily unavailable.', ai_unavailable: true },
    };
    throw err;
  };

  try {
    let caught = null;
    try {
      await api.client.post('/api/chatbot/ask', { message: 'hello' });
    } catch (e) {
      caught = e;
    }
    assert.ok(caught);
    assert.equal(caught.status, 503);
    assert.equal(caught.ai_unavailable, true);
    assert.equal(caught.error, 'AI support assistant is temporarily unavailable.');
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});


test('api.getRecordingConfig hits /api/interview/recording-config and returns flag cleanly', async () => {
  const origAdapter = api.client.defaults.adapter;
  let requestedUrl = null;
  api.client.defaults.adapter = async (config) => {
    requestedUrl = config.url;
    return {
      data: { recordings_enabled: false, retention_days: 30 },
      status: 200,
      statusText: 'OK',
      headers: {},
      config,
    };
  };

  try {
    const out = await api.getRecordingConfig();
    assert.equal(requestedUrl, '/api/interview/recording-config');
    assert.equal(out.recordings_enabled, false);
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});

test('api.client clears stored session tokens on 401 Unauthorized', async () => {
  const origAdapter = api.client.defaults.adapter;
  const origStorage = globalThis.localStorage;
  const store = { token: 'stale-jwt', user: '{"email":"a@b.c"}' };
  globalThis.localStorage = {
    getItem: (k) => store[k] ?? null,
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  };
  api.client.defaults.adapter = async (config) => {
    const err = new Error('Unauthorized');
    err.config = config;
    err.isAxiosError = true;
    err.response = { status: 401, statusText: 'Unauthorized', headers: {}, config, data: { error: 'Token expired' } };
    throw err;
  };

  try {
    let caught = null;
    try {
      await api.getDashboard();
    } catch (e) {
      caught = e;
    }
    assert.equal(caught.status, 401);
    assert.equal(store.token, undefined);
    assert.equal(store.user, undefined);
  } finally {
    api.client.defaults.adapter = origAdapter;
    globalThis.localStorage = origStorage;
  }
});
