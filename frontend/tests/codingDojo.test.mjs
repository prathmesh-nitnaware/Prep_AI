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

test('extractCodingError surfaces 429, 503 AI unavailable, 400 validation, and network errors accurately', () => {
  assert.equal(
    extractCodingError({ status: 429, rate_limited: true, error: 'AI analysis rate limit exceeded.' }),
    'AI analysis rate limit exceeded.'
  );
  assert.equal(
    extractCodingError({ status: 503, ai_unavailable: true, error: 'AI code analysis is temporarily unavailable.' }),
    'AI code analysis is temporarily unavailable.'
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

test('normalizeCodingResult maps DSA AI analysis fields while preserving zero scores and refusing execution claims', () => {
  const analysis = normalizeCodingResult({
    analysis_mode: 'ai_static_analysis',
    execution_performed: true,
    correctness_status: 'likely_correct',
    logical_correctness: 'Uses single-pass hash map.',
    potential_bugs: [],
    edge_cases: ['Empty array'],
    time_complexity: 'O(n)',
    space_complexity: 'O(n)',
    code_quality: 'Clean structure.',
    clarity_score: 0,
    confidence_score: 0,
    feedback: 'Sound logic.',
    suggestions: ['Handle empty array'],
    corrected_approach: 'Optimal as written.',
  });
  assert.equal(analysis.execution_performed, false);
  assert.equal(analysis.leaderboard_awarded, false);
  assert.equal(analysis.correctness_status, 'likely_correct');
  assert.equal(analysis.time_complexity, 'O(n)');
  assert.equal(analysis.space_complexity, 'O(n)');
  assert.deepEqual(analysis.edge_cases, ['Empty array']);
  assert.equal(analysis.clarity_score, 0);
  assert.equal(analysis.confidence_score, 0);
  assert.equal(analysis.is_uncertain, true);

  const withLegacyImprovements = normalizeCodingResult({
    success: true,
    clarity_score: 9,
    confidence_score: 8,
    feedback: 'Clean O(N) pass.',
    improvements: ['Add type hints'],
  });
  assert.deepEqual(withLegacyImprovements.suggestions, ['Add type hints']);

  const boolScore = normalizeCodingResult({
    correctness_status: 'likely_correct',
    clarity_score: true,
    confidence_score: false,
    feedback: 'Ok',
  });
  assert.equal(boolScore.clarity_score, null);
  assert.equal(boolScore.confidence_score, null);
});

test('CodingResultsView renders structured DSA AI analysis, uncertainty, zero scores, and disclaimer without execution claims', () => {
  const soundHtml = renderToStaticMarkup(
    React.createElement(CodingResultsView, {
      submissionError: null,
      result: normalizeCodingResult({
        correctness_status: 'likely_correct',
        logical_correctness: 'Single-pass dictionary tracks seen indices cleanly.',
        potential_bugs: [],
        edge_cases: ['Duplicate elements', 'Negative numbers'],
        time_complexity: 'O(n)',
        space_complexity: 'O(n)',
        code_quality: 'Idiomatic Python with clear naming.',
        clarity_score: 9,
        confidence_score: 9,
        feedback: 'Strong linear-time solution.',
        suggestions: ['Validate non-empty input'],
        corrected_approach: 'No major changes needed.',
      }),
    })
  );
  assert.match(soundHtml, /AI Static Analysis: Logically Sound/);
  assert.match(soundHtml, /Code was not executed or verified against runtime test cases/i);
  assert.match(soundHtml, /TIME_COMPLEXITY/);
  assert.match(soundHtml, /SPACE_COMPLEXITY/);
  assert.match(soundHtml, /O\(n\)/);
  assert.match(soundHtml, /Duplicate elements/);
  assert.match(soundHtml, /Idiomatic Python/);
  assert.match(soundHtml, /Validate non-empty input/);
  assert.match(soundHtml, /No major changes needed\./);
  assert.match(soundHtml, />9\/10</);
  assert.doesNotMatch(soundHtml, /All Tests Passed/);

  const uncertainZeroHtml = renderToStaticMarkup(
    React.createElement(CodingResultsView, {
      submissionError: null,
      result: normalizeCodingResult({
        correctness_status: 'uncertain',
        logical_correctness: 'Helper behavior is undefined statically.',
        potential_bugs: ['Possible index error on empty slice'],
        edge_cases: ['n = 0'],
        time_complexity: 'O(n^2)',
        space_complexity: 'O(1)',
        code_quality: 'Incomplete implementation.',
        clarity_score: 0,
        confidence_score: 0,
        uncertainty_note: 'Missing helper definition prevents full verification.',
        feedback: 'Incomplete logic.',
        suggestions: [],
        corrected_approach: 'Define base case when n == 0.',
      }),
    })
  );
  assert.match(uncertainZeroHtml, /AI Static Analysis: Uncertain Correctness/);
  assert.match(uncertainZeroHtml, /UNCERTAINTY INDICATOR/);
  assert.match(uncertainZeroHtml, /Missing helper definition prevents full verification\./);
  assert.match(uncertainZeroHtml, /Possible index error on empty slice/);
  assert.match(uncertainZeroHtml, />0\/10</);
});

test('CodingResultsView displays unavailable banner cleanly on submissionError', () => {
  const errHtml = renderToStaticMarkup(
    React.createElement(CodingResultsView, {
      result: null,
      submissionError: 'AI code analysis is temporarily unavailable.',
    })
  );
  assert.match(errHtml, /Analysis Unavailable/);
  assert.match(errHtml, /AI code analysis is temporarily unavailable\./);
  assert.doesNotMatch(errHtml, /AI Static Analysis: Logically Sound/);
});
