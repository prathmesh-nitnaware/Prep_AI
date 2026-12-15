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
const { MemoryRouter } = require('react-router-dom');

async function loadResumeResultComponent() {
  const result = await esbuild.build({
    entryPoints: [path.join(frontendRoot, 'src', 'pages', 'ResumeResult.jsx')],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    jsx: 'automatic',
    external: ['react', 'react-dom', 'react-router-dom', 'lucide-react'],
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
  return mod.exports.default;
}

const ResumeResult = await loadResumeResultComponent();

function renderWithState(state) {
  return renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: [{ pathname: '/resume/result', state }] },
      React.createElement(ResumeResult)
    )
  );
}

test('valid ATS score and breakdown render accurately', () => {
  const html = renderWithState({
    job_role: 'Backend Engineer',
    results: {
      score: 84,
      ats_score: 84,
      summary: 'Strong PostgreSQL and API architecture.',
      category_scores: {
        technical_skills_match: 90,
        experience_relevance: 82,
        quantified_impact: 78,
        formatting_ats_parseability: 86,
      },
      extracted_skills: ['Python', 'PostgreSQL'],
      missing_keywords: ['Kubernetes'],
      strengths: ['Designed resilient APIs'],
      improvements: ['Quantify database latency gains'],
      items_to_delete: ['Remove generic objective header'],
      bullet_improvements: [{ original: 'Built APIs', optimized: 'Built APIs handling 5k RPS' }],
      interview_focus_areas: ['Distributed caching'],
    },
  });

  assert.match(html, /84%/);
  assert.match(html, /Strong Match/);
  assert.match(html, /90%/);
  assert.match(html, /82%/);
  assert.match(html, /78%/);
  assert.match(html, /86%/);
  assert.match(html, /Strong PostgreSQL and API architecture\./);
  assert.match(html, /Designed resilient APIs/);
  assert.match(html, /Remove generic objective header/);
});

test('valid zero score renders 0% instead of falling back to 75 or unavailable', () => {
  const html = renderWithState({
    job_role: 'Staff ML Engineer',
    results: {
      score: 0,
      ats_score: 0,
      summary: 'No matching domain experience found.',
      strengths: [],
      improvements: [],
    },
  });

  assert.match(html, />0%</);
  assert.match(html, /Action Required/);
  assert.doesNotMatch(html, /75%/);
  assert.doesNotMatch(html, /AI Resume Evaluation Unavailable/);
});

test('missing, null, boolean, and invalid scores render unavailable without 75 fallback', () => {
  for (const badResults of [
    { summary: 'Missing score field' },
    { score: null, ats_score: null, summary: 'Null score' },
    { score: true, summary: 'Boolean true score' },
    { ats_score: false, summary: 'Boolean false score' },
    { score: 'invalid-number', summary: 'Non-numeric string score' },
  ]) {
    const html = renderWithState({ job_role: 'SWE', results: badResults });
    assert.match(html, /AI Resume Evaluation Unavailable/);
    assert.doesNotMatch(html, /75%/);
    assert.doesNotMatch(html, /Resume demonstrates solid technical foundation/);
    assert.doesNotMatch(html, /Delete generic objective statements/);
  }
});

test('missing category_scores render Unavailable instead of derived score +/- offsets', () => {
  const legacyHtml = renderWithState({
    job_role: 'Full Stack Engineer',
    results: {
      ats_score: 70,
      summary: 'Legacy ATS payload without category breakdown.',
      skills: ['React', 'Node'],
      missing_keywords: ['GraphQL'],
      improvement_tips: ['Add production metrics'],
    },
  });

  assert.match(legacyHtml, /70%/);
  assert.equal((legacyHtml.match(/Unavailable/g) || []).length, 4);
  // Must NOT contain derived 72%, 67%, 60%, 75%
  assert.doesNotMatch(legacyHtml, />72%</);
  assert.doesNotMatch(legacyHtml, />67%</);
  assert.doesNotMatch(legacyHtml, />60%</);
  assert.doesNotMatch(legacyHtml, />75%</);
  // Legacy tips & skills still supported cleanly
  assert.match(legacyHtml, /React/);
  assert.match(legacyHtml, /Add production metrics/);

  const partialHtml = renderWithState({
    job_role: 'Backend Engineer',
    results: {
      score: 80,
      summary: 'Partial category breakdown.',
      category_scores: {
        technical_skills_match: 88,
        experience_relevance: null,
      },
    },
  });
  assert.match(partialHtml, /88%/);
  assert.equal((partialHtml.match(/Unavailable/g) || []).length, 3);
});

test('HTTP 503 with ai_unavailable renders explicit unavailable state', () => {
  const html = renderWithState({
    job_role: 'Backend Engineer',
    results: {
      ai_unavailable: true,
      error: 'AI resume evaluation is temporarily unavailable.',
    },
  });

  assert.match(html, /AI Resume Evaluation Unavailable/);
  assert.match(html, /AI resume evaluation is temporarily unavailable\./);
  assert.match(html, /Retry Resume Scan/);
  assert.doesNotMatch(html, /75%/);
});

test('empty strengths, improvements, and items_to_delete never render fabricated defaults', () => {
  const html = renderWithState({
    job_role: 'SRE',
    results: {
      score: 65,
      summary: 'Moderate infrastructure alignment.',
      strengths: [],
      improvements: [],
    },
  });

  assert.match(html, /65%/);
  assert.match(html, /No verified strengths reported for this evaluation\./);
  assert.match(html, /No additional recommendations reported\./);
  assert.doesNotMatch(html, /Resume demonstrates solid technical foundation and clear structural layout\./);
  assert.doesNotMatch(html, /Add quantified metrics \(e\.g\. latency reductions/);
  assert.doesNotMatch(html, /Delete generic objective statements/);
});

test('missing location state results renders No Resume Audit Data Found', () => {
  const html = renderWithState(null);
  assert.match(html, /No Resume Audit Data Found/);
});

test('deterministic JD keyword match panel renders distinctly from AI evaluation', () => {
  const html = renderWithState({
    job_role: 'Backend Engineer',
    results: {
      score: 82,
      summary: 'Strong backend alignment.',
      evaluation_source: 'ai',
      deterministic_match: {
        available: true,
        jd_keyword_count: 4,
        matched_keywords: ['Python', 'PostgreSQL'],
        missing_keywords: ['Kubernetes', 'Redis'],
        resume_skills: ['Python', 'PostgreSQL', 'Docker'],
        match_percentage: 50,
        method: 'deterministic_keyword_match_v1',
      },
    },
  });

  assert.match(html, /Overall ATS Score \(AI Evaluation\)/);
  assert.match(html, /Deterministic JD Keyword Match/);
  assert.match(html, /Exact Keyword Match Rate:.*50%.*2\/4 JD keywords matched/);
  assert.match(html, /Matched JD Keywords \(2\)/);
  assert.match(html, /Missing JD Keywords \(2\)/);
  assert.match(html, /Kubernetes/);

  const zeroMatchHtml = renderWithState({
    job_role: 'Rust Systems',
    results: {
      score: 40,
      summary: 'Low alignment.',
      deterministic_match: {
        available: true,
        jd_keyword_count: 2,
        matched_keywords: [],
        missing_keywords: ['Rust', 'Kafka'],
        resume_skills: [],
        match_percentage: 0,
      },
    },
  });
  assert.match(zeroMatchHtml, /0%.*0\/2 JD keywords matched/);
});
