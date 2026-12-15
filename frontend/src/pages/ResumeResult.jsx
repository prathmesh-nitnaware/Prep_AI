import React from 'react';
import { useLocation, Link } from 'react-router-dom';
import {
  CheckCircle2,
  ArrowRight,
  RefreshCw,
  Sparkles,
  AlertTriangle,
  FileSearch,
  Zap,
  XCircle,
  FileText,
  Target,
  Layers,
  Award,
  TrendingUp,
  Play,
  Trash2,
  Flame,
} from 'lucide-react';
import './ResumeResult.css';

const parseStrictScore = (val) => {
  if (val === null || val === undefined || typeof val === 'boolean') return null;
  if (typeof val === 'number') {
    return Number.isFinite(val) ? Math.max(0, Math.min(100, Math.round(val))) : null;
  }
  if (typeof val === 'string') {
    const trimmed = val.trim();
    if (!trimmed) return null;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? Math.max(0, Math.min(100, Math.round(parsed))) : null;
  }
  return null;
};

const normalizeStringList = (val) => {
  if (Array.isArray(val)) {
    return val
      .filter((item) => typeof item === 'string' || typeof item === 'number')
      .map((item) => String(item).trim())
      .filter(Boolean);
  }
  if (typeof val === 'string' && val.trim()) {
    return [val.trim()];
  }
  return [];
};

const CATEGORY_DEFINITIONS = [
  { key: 'technical_skills_match', label: 'Technical Skills Match' },
  { key: 'experience_relevance', label: 'Experience Relevance' },
  { key: 'quantified_impact', label: 'Quantified Impact & Metrics' },
  { key: 'formatting_ats_parseability', label: 'Formatting & Parseability' },
];

const ResumeResult = () => {
  const location = useLocation();

  const results = location.state?.results || null;
  const jobRole = location.state?.job_role || 'Target Role';

  if (!results) {
    return (
      <div className="resume-result-page" style={{ alignItems: 'center' }}>
        <div className="result-header-card" style={{ maxWidth: '500px', margin: '4rem auto', flexDirection: 'column', textAlign: 'center' }}>
          <FileSearch size={40} style={{ color: '#8c8ca0', margin: '0 auto' }} />
          <h2 style={{ fontSize: '1.25rem', color: '#ffffff', margin: 0 }}>No Resume Audit Data Found</h2>
          <p style={{ fontSize: '0.875rem', color: '#8c8ca0', margin: 0 }}>
            Upload your resume PDF to run a full ATS match analysis against your target placement role.
          </p>
          <Link to="/resume/upload" className="btn-dash-primary" style={{ marginTop: '0.5rem' }}>
            Go to Resume Upload
          </Link>
        </div>
      </div>
    );
  }

  const rawScore = results.score !== undefined && results.score !== null ? results.score : results.ats_score;
  const score = parseStrictScore(rawScore);
  const isAiUnavailable = Boolean(
    results.ai_unavailable ||
    results.status === 503 ||
    location.state?.aiUnavailable ||
    location.state?.errorStatus === 503
  );

  if (isAiUnavailable || score === null) {
    const unavailableMessage =
      (typeof results.error === 'string' && results.error.trim()) ||
      (typeof results.message === 'string' && results.message.trim()) ||
      (isAiUnavailable
        ? 'AI resume evaluation is temporarily unavailable. Please try scanning again shortly.'
        : 'ATS evaluation score is unavailable for this response.');

    return (
      <div className="resume-result-page" style={{ alignItems: 'center' }}>
        <div className="result-header-card" style={{ maxWidth: '540px', margin: '4rem auto', flexDirection: 'column', textAlign: 'center' }}>
          <AlertTriangle size={40} style={{ color: '#f59e0b', margin: '0 auto' }} />
          <h2 style={{ fontSize: '1.25rem', color: '#ffffff', margin: 0 }}>
            AI Resume Evaluation Unavailable
          </h2>
          <p style={{ fontSize: '0.875rem', color: '#8c8ca0', margin: 0, lineHeight: 1.5 }}>
            {unavailableMessage}
          </p>
          <div style={{ display: 'flex', gap: '0.75rem', marginTop: '0.75rem', justifyContent: 'center' }}>
            <Link to="/resume/upload" className="btn-dash-primary">
              <RefreshCw size={14} /> Retry Resume Scan
            </Link>
            <Link to="/dashboard" className="btn-dash-outline">
              Back to Dashboard
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const isGood = score >= 80;
  const isFair = score >= 60 && score < 80;

  const badgeType = isGood ? 'success' : isFair ? 'warning' : 'danger';
  const badgeText = isGood ? 'Strong Match' : isFair ? 'Moderate Match' : 'Action Required';

  const summary = typeof results.summary === 'string' ? results.summary.trim() : '';
  const skills = normalizeStringList(results.skills !== undefined ? results.skills : results.extracted_skills);
  const missingSkills = normalizeStringList(results.missing_skills !== undefined ? results.missing_skills : results.missing_keywords);
  const strengths = normalizeStringList(results.strengths);
  const improvements = normalizeStringList(
    results.improvements !== undefined
      ? results.improvements
      : (results.improvement_tips !== undefined ? results.improvement_tips : results.weaknesses)
  );
  const itemsToDelete = normalizeStringList(
    results.items_to_delete !== undefined
      ? results.items_to_delete
      : (results.parts_to_delete !== undefined ? results.parts_to_delete : results.deletions)
  );

  const rawCatScores =
    results.category_scores && typeof results.category_scores === 'object' && !Array.isArray(results.category_scores)
      ? results.category_scores
      : null;

  const bulletImprovements = Array.isArray(results.bullet_improvements)
    ? results.bullet_improvements.filter(
        (b) => b && typeof b === 'object' && typeof b.original === 'string' && typeof b.optimized === 'string'
      )
    : [];
  const interviewFocusAreas = normalizeStringList(results.interview_focus_areas);

  const detMatch =
    results.deterministic_match &&
    typeof results.deterministic_match === 'object' &&
    !Array.isArray(results.deterministic_match)
      ? results.deterministic_match
      : null;
  const detAvailable = Boolean(detMatch?.available);
  const detMatchPct = detAvailable ? parseStrictScore(detMatch?.match_percentage) : null;
  const detMatched = normalizeStringList(detMatch?.matched_keywords);
  const detMissing = normalizeStringList(detMatch?.missing_keywords);
  const detResumeSkills = normalizeStringList(detMatch?.resume_skills);
  const detTotal =
    typeof detMatch?.jd_keyword_count === 'number' && Number.isFinite(detMatch.jd_keyword_count)
      ? detMatch.jd_keyword_count
      : detMatched.length + detMissing.length;

  return (
    <div className="resume-result-page">
      <div className="resume-result-container">
        {/* Header Card */}
        <div className="result-header-card">
          <div className="result-header-left">
            <div className="result-role-tag">
              <Target size={12} /> {jobRole}
            </div>
            <h1 className="result-title">Resume ATS Match Audit Report</h1>
          </div>

          <div style={{ display: 'flex', gap: '0.75rem' }}>
            <Link to="/resume/upload" className="btn-dash-outline">
              <RefreshCw size={13} /> Re-scan Resume
            </Link>
            <Link to="/interview/setup" className="btn-dash-primary">
              <Play size={14} fill="currentColor" /> Practice Interview
            </Link>
          </div>
        </div>

        {/* 2-Column Grid */}
        <div className="result-grid-layout">
          {/* Score Column & Category Breakdown */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
            <div className="score-overview-card">
              <span style={{ fontSize: '0.775rem', fontWeight: 600, textTransform: 'uppercase', color: '#8c8ca0', letterSpacing: '0.04em' }}>
                Overall ATS Score (AI Evaluation)
              </span>

              <div style={{ fontSize: '3.2rem', fontWeight: 800, color: '#ffffff', lineHeight: 1 }}>
                {score}%
              </div>

              <div className={`score-badge-pill ${badgeType}`}>
                {badgeText}
              </div>

              <p style={{ fontSize: '0.8rem', color: '#7c7c90', margin: '0.25rem 0 0 0', lineHeight: 1.4 }}>
                AI-generated evaluation calibrated against requirements for {jobRole}.
              </p>
            </div>

            {/* Category Breakdown Progress Bars */}
            <div className="result-panel">
              <h3 className="result-panel-heading">
                <Layers size={15} style={{ color: '#7c5cfc' }} /> AI Category Breakdown
              </h3>

              <div className="category-bars-list">
                {CATEGORY_DEFINITIONS.map(({ key, label }) => {
                  const catVal = rawCatScores ? parseStrictScore(rawCatScores[key]) : null;
                  return (
                    <div key={key} className="category-bar-item">
                      <div className="category-bar-header">
                        <span>{label}</span>
                        <span>{catVal !== null ? `${catVal}%` : 'Unavailable'}</span>
                      </div>
                      <div className="category-bar-track">
                        <div className="category-bar-fill" style={{ width: catVal !== null ? `${catVal}%` : '0%' }}></div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Details Column */}
          <div className="details-column">
            {/* Deterministic JD Keyword Match */}
            {detMatch && (
              <div className="result-panel">
                <h3 className="result-panel-heading">
                  <Target size={15} style={{ color: '#36a3ff' }} /> Deterministic JD Keyword Match
                </h3>
                {detAvailable && detMatchPct !== null ? (
                  <p style={{ fontSize: '0.875rem', color: '#d0d0e4', lineHeight: 1.5, margin: '0 0 0.75rem 0' }}>
                    Exact Keyword Match Rate: <strong>{detMatchPct}%</strong> ({detMatched.length}/{detTotal} JD keywords matched)
                  </p>
                ) : (
                  <p style={{ fontSize: '0.85rem', color: '#8c8ca0', lineHeight: 1.5, margin: '0 0 0.75rem 0' }}>
                    No canonical technical keywords found in job description; deterministic match percentage unavailable.
                  </p>
                )}

                {detMatched.length > 0 && (
                  <div style={{ marginBottom: '0.75rem' }}>
                    <div style={{ fontSize: '0.75rem', color: '#8c8ca0', marginBottom: '0.35rem', textTransform: 'uppercase' }}>
                      Matched JD Keywords ({detMatched.length})
                    </div>
                    <div className="skills-tags-wrap">
                      {detMatched.map((kw, idx) => (
                        <span key={idx} className="skill-tag">{kw}</span>
                      ))}
                    </div>
                  </div>
                )}

                {detMissing.length > 0 && (
                  <div style={{ marginBottom: '0.75rem' }}>
                    <div style={{ fontSize: '0.75rem', color: '#8c8ca0', marginBottom: '0.35rem', textTransform: 'uppercase' }}>
                      Missing JD Keywords ({detMissing.length})
                    </div>
                    <div className="skills-tags-wrap">
                      {detMissing.map((kw, idx) => (
                        <span key={idx} className="missing-tag">- {kw}</span>
                      ))}
                    </div>
                  </div>
                )}

                {detResumeSkills.length > 0 && (
                  <div>
                    <div style={{ fontSize: '0.75rem', color: '#8c8ca0', marginBottom: '0.35rem', textTransform: 'uppercase' }}>
                      Verified Resume Skills (Deterministic Extract: {detResumeSkills.length})
                    </div>
                    <div className="skills-tags-wrap">
                      {detResumeSkills.map((sk, idx) => (
                        <span key={idx} className="skill-tag">{sk}</span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Executive Summary */}
            {summary && (
              <div className="result-panel">
                <h3 className="result-panel-heading">
                  <Zap size={15} className="result-panel-heading-icon" /> AI Assessment Summary
                </h3>
                <p style={{ fontSize: '0.875rem', color: '#b4b4c8', lineHeight: 1.6, margin: 0 }}>
                  {summary}
                </p>
              </div>
            )}

            {/* Extracted Skills */}
            {skills.length > 0 && (
              <div className="result-panel">
                <h3 className="result-panel-heading">
                  <CheckCircle2 size={15} style={{ color: '#10b981' }} /> AI Detected Skills ({skills.length})
                </h3>
                <div className="skills-tags-wrap">
                  {skills.map((skill, idx) => (
                    <span key={idx} className="skill-tag">
                      {skill}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* Missing Skills */}
            {missingSkills.length > 0 && (
              <div className="result-panel">
                <h3 className="result-panel-heading">
                  <AlertTriangle size={15} style={{ color: '#f59e0b' }} /> AI Recommended Keywords ({missingSkills.length})
                </h3>
                <div className="skills-tags-wrap">
                  {missingSkills.map((skill, idx) => (
                    <span key={idx} className="missing-tag">
                      + {skill}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Brutally Honest Fluff Removal Section */}
        {itemsToDelete.length > 0 && (
          <div className="result-panel delete-fluff-panel">
            <h3 className="result-panel-heading" style={{ color: '#ef4444' }}>
              <Trash2 size={16} style={{ color: '#ef4444' }} /> Brutally Honest Fluff Removal — What to Delete
            </h3>
            <p style={{ fontSize: '0.8rem', color: '#fca5a5', margin: '-0.35rem 0 0.5rem 0', opacity: 0.9 }}>
              The following lines, buzzwords, or filler sections degrade your ATS score and should be completely removed from your resume:
            </p>
            <ul className="resume-audit-bullet-list">
              {itemsToDelete.map((item, idx) => (
                <li key={idx} className="resume-audit-bullet-item delete-bullet-item">
                  <XCircle size={15} style={{ color: '#ef4444', flexShrink: 0, marginTop: '2px' }} />
                  <span style={{ color: '#fecaca', fontWeight: 500 }}>{item}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* Strengths & Improvements Checklist */}
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1.5rem' }}>
          {/* Key Strengths */}
          <div className="result-panel">
            <h3 className="result-panel-heading">
              <Award size={15} style={{ color: '#10b981' }} /> Verified Strengths
            </h3>
            <ul className="resume-audit-bullet-list">
              {strengths.length > 0 ? (
                strengths.map((item, idx) => (
                  <li key={idx} className="resume-audit-bullet-item">
                    <CheckCircle2 size={14} style={{ color: '#10b981', flexShrink: 0, marginTop: '2px' }} />
                    <span>{item}</span>
                  </li>
                ))
              ) : (
                <li className="resume-audit-bullet-item">
                  <span style={{ color: '#8c8ca0' }}>No verified strengths reported for this evaluation.</span>
                </li>
              )}
            </ul>
          </div>

          {/* Actionable Improvements */}
          <div className="result-panel">
            <h3 className="result-panel-heading">
              <TrendingUp size={15} style={{ color: '#f59e0b' }} /> Actionable Recommendations
            </h3>
            <ul className="resume-audit-bullet-list">
              {improvements.length > 0 ? (
                improvements.map((item, idx) => (
                  <li key={idx} className="resume-audit-bullet-item">
                    <AlertTriangle size={14} style={{ color: '#f59e0b', flexShrink: 0, marginTop: '2px' }} />
                    <span>{item}</span>
                  </li>
                ))
              ) : (
                <li className="resume-audit-bullet-item">
                  <span style={{ color: '#8c8ca0' }}>No additional recommendations reported.</span>
                </li>
              )}
            </ul>
          </div>
        </div>

        {/* Bullet Point Optimizer */}
        {bulletImprovements.length > 0 && (
          <div className="result-panel">
            <h3 className="result-panel-heading">
              <Sparkles size={15} style={{ color: '#7c5cfc' }} /> High-Impact Bullet Point Rewrites
            </h3>
            <div className="bullet-optimizer-list">
              {bulletImprovements.map((b, idx) => (
                <div key={idx} className="bullet-rewrite-card">
                  <div className="bullet-box-label original">Original Bullet Point:</div>
                  <p className="bullet-text-content" style={{ opacity: 0.75 }}>{b.original}</p>
                  
                  <div className="bullet-box-label optimized" style={{ marginTop: '0.35rem' }}>
                    <Sparkles size={12} /> ATS-Optimized Version:
                  </div>
                  <p className="bullet-text-content" style={{ fontWeight: 500, color: '#10b981' }}>{b.optimized}</p>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Interview Focus Areas */}
        {interviewFocusAreas.length > 0 && (
          <div className="result-panel">
            <h3 className="result-panel-heading">
              <Target size={15} style={{ color: '#36a3ff' }} /> Tailored Technical Interview Preparation Guidance
            </h3>
            <ul className="resume-audit-bullet-list">
              {interviewFocusAreas.map((tip, idx) => (
                <li key={idx} className="resume-audit-bullet-item">
                  <ArrowRight size={14} style={{ color: '#36a3ff', flexShrink: 0, marginTop: '2px' }} />
                  <span>{tip}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
};

export default ResumeResult;
