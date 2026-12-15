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

async function loadModule(entryRelPath) {
  const result = await esbuild.build({
    entryPoints: [path.join(frontendRoot, entryRelPath)],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    jsx: 'automatic',
    define: { 'import.meta.env': '{}' },
    external: ['react', 'react-dom', 'react-router-dom', 'lucide-react', 'axios'],
    plugins: [
      {
        name: 'ignore-css',
        setup(build) {
          build.onResolve({ filter: /\.css$/ }, (args) => ({
            path: args.path,
            namespace: 'ignore-css',
          }));
          build.onLoad({ filter: /.*/, namespace: 'ignore-css' }, () => ({
            contents: '',
            loader: 'js',
          }));
        },
      },
    ],
  });

  const code = result.outputFiles[0].text;
  const mod = { exports: {} };
  const fn = new Function('require', 'module', 'exports', code);
  fn(require, mod, mod.exports);
  return mod.exports;
}

const { api } = await loadModule('src/services/api.js');
const { extractResumeUploadError, submitResumeAnalysis } = await loadModule('src/pages/ResumeUpload.jsx');

function makeAxiosHttpError(config, status, data) {
  const err = new Error(`Request failed with status code ${status}`);
  err.config = config;
  err.isAxiosError = true;
  err.response = { status, statusText: 'Error', headers: {}, config, data };
  return err;
}

test('HTTP 503 from api.scoreResume preserves status and error message for ResumeUpload', async () => {
  const origAdapter = api.client.defaults.adapter;
  api.client.defaults.adapter = async (config) => {
    throw makeAxiosHttpError(config, 503, {
      error: 'AI resume evaluation is temporarily unavailable.',
      ai_unavailable: true,
    });
  };

  try {
    let caught = null;
    try {
      await submitResumeAnalysis({
        file: new Blob(['%PDF-1.4'], { type: 'application/pdf' }),
        targetRole: 'Backend Engineer',
        scoreResume: api.scoreResume,
        navigate: () => {
          throw new Error('Should not navigate on 503');
        },
      });
    } catch (err) {
      caught = err;
    }

    assert.ok(caught);
    assert.equal(caught.status, 503);
    assert.equal(caught.ai_unavailable, true);
    assert.equal(
      extractResumeUploadError(caught),
      'AI resume evaluation is temporarily unavailable.'
    );
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});

test('ai_unavailable response without custom message renders clear guidance', () => {
  const msg = extractResumeUploadError({ ai_unavailable: true, status: 503 });
  assert.match(msg, /temporarily unavailable/i);

  const rawMsg = extractResumeUploadError({ response: { status: 503, data: { ai_unavailable: true } } });
  assert.match(rawMsg, /temporarily unavailable/i);
});

test('HTTP 400 validation error extracts exact backend error message', async () => {
  const origAdapter = api.client.defaults.adapter;
  api.client.defaults.adapter = async (config) => {
    throw makeAxiosHttpError(config, 400, {
      error: 'Invalid PDF file structure.',
    });
  };

  try {
    let caught = null;
    try {
      await api.scoreResume(new FormData());
    } catch (err) {
      caught = err;
    }

    assert.ok(caught);
    assert.equal(caught.status, 400);
    assert.equal(extractResumeUploadError(caught), 'Invalid PDF file structure.');
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});

test('network failure reports connection error cleanly without mislabeling as Server error', async () => {
  const origAdapter = api.client.defaults.adapter;
  api.client.defaults.adapter = async (config) => {
    const netErr = new Error('Network Error');
    netErr.config = config;
    netErr.isAxiosError = true;
    throw netErr;
  };

  try {
    let caught = null;
    try {
      await api.scoreResume(new FormData());
    } catch (err) {
      caught = err;
    }

    assert.ok(caught);
    assert.equal(caught.networkError, true);
    assert.equal(caught.status, null);
    assert.match(extractResumeUploadError(caught), /Network error|connection/i);
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});

test('successful upload resolves evaluation and navigates to /resume/result', async () => {
  const origAdapter = api.client.defaults.adapter;
  const mockResult = { score: 85, ats_score: 85, summary: 'Strong fit.' };
  api.client.defaults.adapter = async (config) => ({
    data: mockResult,
    status: 200,
    statusText: 'OK',
    headers: {},
    config,
  });

  const navCalls = [];
  try {
    const out = await submitResumeAnalysis({
      file: new Blob(['%PDF-1.4'], { type: 'application/pdf' }),
      targetRole: 'SRE',
      scoreResume: api.scoreResume,
      navigate: (to, opts) => navCalls.push({ to, opts }),
    });

    assert.deepEqual(out, mockResult);
    assert.equal(navCalls.length, 1);
    assert.equal(navCalls[0].to, '/resume/result');
    assert.deepEqual(navCalls[0].opts, {
      state: { results: mockResult, job_role: 'SRE' },
    });
  } finally {
    api.client.defaults.adapter = origAdapter;
  }
});
