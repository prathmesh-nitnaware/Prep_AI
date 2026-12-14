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
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

async function loadCodingDojoModule() {
  const result = await esbuild.build({
    entryPoints: [path.join(frontendRoot, 'src', 'pages', 'CodingDojo.jsx')],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    jsx: 'automatic',
    define: { 'import.meta.env': '{}' },
    external: ['react', 'react-dom', 'react-router-dom', 'lucide-react', '@monaco-editor/react', 'axios'],
    plugins: [
      {
        name: 'ignore-css-and-monaco',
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

const { extractCodingError, normalizeCodingResult, CodingResultsView } = await loadCodingDojoModule();

test('extractCodingError surfaces 503, 400 validation, and network errors accurately', () => {
  assert.equal(
    extractCodingError({ status: 503, ai_unavailable: true, error: 'AI code evaluation is temporarily unavailable.' }),
    'AI code evaluation is temporarily unavailable.'
  );
  assert.match(extractCodingError({ status: 503, ai_unavailable: true }), /temporarily unavailable/i);
  assert.equal(
    extractCodingError({ status: 400, error: 'Unsupported programming language.' }),
    'Unsupported programming language.'
  );
  assert.match(
    extractCodingError({ networkError: true, status: null, message: 'Network Error' }),
    /Network error|connection/i
  );
});

test('normalizeCodingResult maps suggestions and legacy improvements while preserving zero scores', () => {
  const withSuggestions = normalizeCodingResult({
    success: false,
    clarity_score: 0,
    confidence_score: 0,
    feedback: 'Missing base case.',
    suggestions: ['Check empty array input', 'Avoid nested loop'],
  });
  assert.equal(withSuggestions.success, false);
  assert.equal(withSuggestions.clarity_score, 0);
  assert.equal(withSuggestions.confidence_score, 0);
  assert.deepEqual(withSuggestions.suggestions, ['Check empty array input', 'Avoid nested loop']);

  const withLegacyImprovements = normalizeCodingResult({
    success: true,
    clarity_score: 9,
    confidence_score: 8,
    feedback: 'Clean O(N) pass.',
    improvements: ['Add type hints'],
  });
  assert.deepEqual(withLegacyImprovements.suggestions, ['Add type hints']);

  // Booleans must NOT coerce to 1/0 scores
  const boolScore = normalizeCodingResult({
    success: true,
    clarity_score: true,
    confidence_score: false,
    feedback: 'Ok',
  });
  assert.equal(boolScore.clarity_score, null);
  assert.equal(boolScore.confidence_score, null);
});

test('CodingResultsView uses AI review wording (never live test execution) and renders zero scores and suggestions', () => {
  const passHtml = renderToStaticMarkup(
    React.createElement(CodingResultsView, {
      submissionError: null,
      result: normalizeCodingResult({
        success: true,
        clarity_score: 9,
        confidence_score: 8,
        feedback: 'Optimal O(N) hash map approach.',
        suggestions: ['Validate non-empty input'],
      }),
    })
  );
  assert.match(passHtml, /AI Review Passed/);
  assert.match(passHtml, /no live runtime test execution occurred/i);
  assert.doesNotMatch(passHtml, /All logic tests passed successfully/i);
  assert.match(passHtml, /Validate non-empty input/);
  assert.match(passHtml, />9\/10</);

  const zeroFailHtml = renderToStaticMarkup(
    React.createElement(CodingResultsView, {
      submissionError: null,
      result: normalizeCodingResult({
        success: false,
        clarity_score: 0,
        confidence_score: 0,
        feedback: 'Empty logic.',
        suggestions: [],
      }),
    })
  );
  assert.match(zeroFailHtml, /Revision Suggested/);
  assert.match(zeroFailHtml, />0\/10</);
  assert.match(zeroFailHtml, /No additional optimizations suggested\./);
});

test('CodingResultsView displays unavailable banner cleanly on submissionError', () => {
  const errHtml = renderToStaticMarkup(
    React.createElement(CodingResultsView, {
      result: null,
      submissionError: 'AI code evaluation is temporarily unavailable.',
    })
  );
  assert.match(errHtml, /Evaluation Unavailable/);
  assert.match(errHtml, /AI code evaluation is temporarily unavailable\./);
  assert.doesNotMatch(errHtml, /AI Review Passed/);
});
