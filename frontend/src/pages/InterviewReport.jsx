import React, { useEffect, useState, useCallback } from 'react';
import { useLocation, useParams, Link } from 'react-router-dom';
import {
  AlertTriangle,
  ChevronLeft,
  Download,
  Activity,
  Layers,
  ShieldCheck,
  Loader2,
  CheckCircle2,
  XCircle,
  RefreshCw,
  Trash2,
  Video,
} from 'lucide-react';
import { api } from '../services/api';
import './InterviewReport.css';

const STAGE_NAMES = [
  'Technical Fundamentals',
  'Applied Scenario',
  'Deep Technical Probing',
  'System Architecture',
  'Behavioral (STAR)',
];

const InterviewReport = () => {
  const { sessionId: paramSessionId } = useParams();
  const location = useLocation();

  const { history = [], config = {}, session_id = null } = location.state || {};
  const activeSessionId = paramSessionId || session_id || config?.id || config?._id;
  const [serverReport, setServerReport] = useState(null);
  const [loadingReport, setLoadingReport] = useState(Boolean(activeSessionId));
  const [reportError, setReportError] = useState(null);
  const [recordingBlobUrl, setRecordingBlobUrl] = useState(null);
  const [recordingDeleted, setRecordingDeleted] = useState(false);

  const fetchAuthoritativeReport = useCallback(async () => {
    if (!activeSessionId) {
      setLoadingReport(false);
      return;
    }
    try {
      setLoadingReport(true);
      setReportError(null);
      const data = await api.getInterviewReport(activeSessionId);
      if (data && data.report) {
        setServerReport(data.report);
      } else {
        setReportError('Interview report could not be loaded.');
      }
    } catch (err) {
      console.warn('Could not fetch server report:', err);
      setReportError(
        err?.error ||
          err?.message ||
          'AI report synthesis is currently unavailable. Your interview answers remain saved.'
      );
    } finally {
      setLoadingReport(false);
    }
  }, [activeSessionId]);

  useEffect(() => {
    fetchAuthoritativeReport();
  }, [fetchAuthoritativeReport]);

  useEffect(() => {
    return () => {
      if (recordingBlobUrl) {
        URL.revokeObjectURL(recordingBlobUrl);
      }
    };
  }, [recordingBlobUrl]);

  const handleLoadRecording = async () => {
    if (!activeSessionId) return;
    try {
      const blob = await api.fetchInterviewRecordingBlob(activeSessionId);
      const url = URL.createObjectURL(blob);
      setRecordingBlobUrl(url);
    } catch (err) {
      alert(err?.error || 'Failed to load session recording.');
    }
  };

  const handleDeleteRecording = async () => {
    if (!activeSessionId) return;
    if (!window.confirm('Permanently delete your saved interview recording?')) return;
    try {
      await api.deleteInterviewRecording(activeSessionId);
      if (recordingBlobUrl) URL.revokeObjectURL(recordingBlobUrl);
      setRecordingBlobUrl(null);
      setRecordingDeleted(true);
    } catch (err) {
      alert(err?.error || 'Failed to delete recording.');
    }
  };

  if (loadingReport) {
    return (
      <div className="report-audit-page" style={{ alignItems: 'center' }}>
        <div className="pillar-panel" style={{ maxWidth: '500px', margin: '4rem auto', textAlign: 'center', alignItems: 'center' }}>
          <Loader2 size={36} className="spin" style={{ color: '#7c5cfc' }} />
          <h2 style={{ fontSize: '1.25rem', color: '#ffffff', margin: 0 }}>Generating Performance Review...</h2>
          <p style={{ fontSize: '0.85rem', color: '#8c8ca0', margin: 0 }}>
            Synthesizing technical accuracy, evidence rationales, trade-offs, and communication telemetry.
          </p>
        </div>
      </div>
    );
  }

  if (reportError && !serverReport) {
    return (
      <div className="report-audit-page" style={{ alignItems: 'center' }}>
        <div className="pillar-panel" style={{ maxWidth: '520px', margin: '4rem auto', textAlign: 'center', alignItems: 'center' }}>
          <AlertTriangle size={36} style={{ color: '#f59e0b' }} />
          <h2 style={{ fontSize: '1.25rem', color: '#ffffff', margin: 0 }}>Report Temporarily Unavailable</h2>
          <p style={{ fontSize: '0.85rem', color: '#8c8ca0', margin: 0 }}>
            {reportError}
          </p>
          <div style={{ display: 'flex', gap: '0.75rem', marginTop: '0.75rem' }}>
            <button type="button" className="btn-dash-primary" onClick={fetchAuthoritativeReport}>
              <RefreshCw size={14} /> Retry Report
            </button>
            <Link to="/dashboard" className="report-back-link">
              Back to Dashboard
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const effectiveHistory = (serverReport?.answers && serverReport.answers.length > 0)
    ? serverReport.answers
    : history;

  if (!effectiveHistory || effectiveHistory.length === 0) {
    return (
      <div className="report-audit-page" style={{ alignItems: 'center' }}>
        <div className="pillar-panel" style={{ maxWidth: '480px', margin: '4rem auto', textAlign: 'center', alignItems: 'center' }}>
          <AlertTriangle size={36} style={{ color: '#f59e0b' }} />
          <h2 style={{ fontSize: '1.25rem', color: '#ffffff', margin: 0 }}>No Session Data Available</h2>
          <p style={{ fontSize: '0.85rem', color: '#8c8ca0', margin: 0 }}>
            Complete an interview session to generate a verified evaluation report.
          </p>
          <Link to="/interview/setup" className="btn-dash-primary" style={{ marginTop: '0.5rem' }}>
            Start Mock Interview
          </Link>
        </div>
      </div>
    );
  }

  const totalQuestions = serverReport?.questions_total ?? effectiveHistory.length;
  const answeredCount = serverReport?.questions_answered ?? effectiveHistory.filter((item) => !item.skipped && !item.feedback?.skipped).length;
  const skippedCount = serverReport?.questions_skipped ?? Math.max(0, totalQuestions - answeredCount);

  const overallScore = serverReport?.overall_score ?? 0;
  const contentScore = serverReport?.content_score ?? 0;
  const deliveryScore = serverReport?.delivery_score ?? 0;

  const hasVoice = Boolean(serverReport?.delivery_metrics?.voice_available);
  const hasCamera = Boolean(serverReport?.delivery_metrics?.camera_available);
  const isDeliveryRecorded = hasVoice || hasCamera;

  const comp = serverReport?.competency_breakdown || {};
  const fundamentalsScore = comp.technical_fundamentals ?? 0;
  const appliedScore = comp.architectural_depth ?? 0;
  const deepTechScore = comp.problem_solving_reasoning ?? 0;
  const clarityDimScore = comp.delivery_clarity ?? 0;
  const behavioralScore = comp.behavioral_ownership;

  const getTier = (score) => {
    if (answeredCount === 0) return { label: 'Incomplete — No Evaluated Answers', color: '#f59e0b', bg: 'rgba(245, 158, 11, 0.12)' };
    if (score >= 85) return { label: 'Placement Ready — High Competency', color: '#10b981', bg: 'rgba(16, 185, 129, 0.12)' };
    if (score >= 70) return { label: 'Strong Placement Candidate', color: '#36a3ff', bg: 'rgba(54, 163, 255, 0.12)' };
    if (score >= 55) return { label: 'Developing — Review Key Concepts', color: '#f59e0b', bg: 'rgba(245, 158, 11, 0.12)' };
    return { label: 'Needs Substantial Practice', color: '#ef4444', bg: 'rgba(239, 68, 68, 0.12)' };
  };

  const tier = getTier(overallScore);
  const displayRole = serverReport?.role || config?.role || 'Software Engineer';

  return (
    <div className="report-audit-page">
      <div className="report-audit-container">
        {/* Top Actions */}
        <div className="report-top-actions">
          <Link to="/dashboard" className="report-back-link">
            <ChevronLeft size={15} /> Back to Dashboard
          </Link>

          <button
            type="button"
            className="btn-dash-primary"
            onClick={() => window.print()}
          >
            <Download size={14} /> Print Audit PDF
          </button>
        </div>

        {/* Hero Performance Overview */}
        <div className="report-hero-panel">
          <div className="report-hero-meta">
            <div className="report-badge-tag">
              <ShieldCheck size={13} />
              <span>OFFICIAL PLACEMENT AUDIT</span>
            </div>
            <h1 className="report-hero-title">
              {displayRole} Mock Interview Report
            </h1>
            <p className="report-hero-sub">
              Evaluated {answeredCount} of {totalQuestions} questions{skippedCount > 0 ? ` (${skippedCount} skipped)` : ''}.
            </p>
            {serverReport?.summary && (
              <p style={{ fontSize: '0.85rem', color: '#b4b4c8', marginTop: '0.5rem', lineHeight: 1.5 }}>
                {serverReport.summary}
              </p>
            )}
          </div>

          <div className="report-score-gauge-box">
            <div style={{ fontSize: '3.2rem', fontWeight: 800, color: '#ffffff', lineHeight: 1 }}>
              {overallScore}%
            </div>
            <div
              className="overall-score-pill"
              style={{ color: tier.color, background: tier.bg, border: `1px solid ${tier.color}33` }}
            >
              {tier.label}
            </div>
          </div>
        </div>

        {/* Optional Private Session Recording Controls */}
        {serverReport?.recording_available && !recordingDeleted && (
          <div className="pillar-panel" style={{ marginBottom: '1.25rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.75rem' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                <Video size={16} style={{ color: '#7c5cfc' }} />
                <span style={{ fontWeight: 600, color: '#ffffff' }}>Private Session Recording (Consented)</span>
              </div>
              <div style={{ display: 'flex', gap: '0.5rem' }}>
                {!recordingBlobUrl && (
                  <button type="button" className="btn-dash-primary" onClick={handleLoadRecording}>
                    Load Recording
                  </button>
                )}
                <button type="button" className="report-back-link" onClick={handleDeleteRecording} style={{ color: '#ef4444' }}>
                  <Trash2 size={14} /> Delete Recording
                </button>
              </div>
            </div>
            {recordingBlobUrl && (
              <video controls src={recordingBlobUrl} style={{ width: '100%', maxHeight: '320px', marginTop: '0.75rem', borderRadius: '8px' }} />
            )}
          </div>
        )}

        {/* 85/15 Architecture & 5-Dimension Competencies */}
        <div className="performance-pillars-grid">
          {/* 85% Content / 15% Delivery */}
          <div className="pillar-panel">
            <h3 className="pillar-heading">
              <Activity size={16} style={{ color: '#7c5cfc' }} /> Evaluation Architecture
            </h3>

            <div className="score-split-row">
              <div className="score-split-card">
                <span className="split-score-num">{contentScore}%</span>
                <span className="split-score-lbl">
                  {!isDeliveryRecorded ? 'Content (100% Score)' : 'Content (85%)'}
                </span>
                <span className="split-score-desc">Technical accuracy, depth, and trade-offs.</span>
              </div>

              <div className="score-split-card" style={!isDeliveryRecorded ? { opacity: 0.75 } : {}}>
                <span className="split-score-num">{!isDeliveryRecorded ? 'N/A' : `${deliveryScore}%`}</span>
                <span className="split-score-lbl">
                  {!isDeliveryRecorded ? 'Delivery (Not Recorded)' : 'Delivery (15%)'}
                </span>
                <span className="split-score-desc">
                  {!isDeliveryRecorded
                    ? 'Typed response mode. 100% of score is based on technical content.'
                    : `Recorded modalities: ${[hasVoice ? 'Voice' : null, hasCamera ? 'Camera' : null].filter(Boolean).join(' & ')}.`}
                </span>
              </div>
            </div>

            <p style={{ fontSize: '0.775rem', color: '#7c7c90', margin: 0, lineHeight: 1.45 }}>
              {!isDeliveryRecorded
                ? 'Typed response mode active: Your total score is 100% based on technical content accuracy (microphone/camera telemetry was not recorded and did not penalize your score).'
                : 'Hardware limitations do not penalize content scores. Delivery coaching is strictly separated to guarantee scoring integrity.'}
            </p>
          </div>

          {/* 5-Dimension Competency Progress */}
          <div className="pillar-panel">
            <h3 className="pillar-heading">
              <Layers size={16} style={{ color: '#7c5cfc' }} /> Competency Breakdown
            </h3>

            <div className="dimensions-list">
              <div className="dim-item">
                <div className="dim-header">
                  <span>1. Technical Fundamentals</span>
                  <span style={{ fontWeight: 700, color: '#ffffff' }}>{fundamentalsScore}%</span>
                </div>
                <div className="dim-track">
                  <div className="dim-fill" style={{ width: `${fundamentalsScore}%` }}></div>
                </div>
              </div>

              <div className="dim-item">
                <div className="dim-header">
                  <span>2. Architectural Depth</span>
                  <span style={{ fontWeight: 700, color: '#ffffff' }}>{appliedScore}%</span>
                </div>
                <div className="dim-track">
                  <div className="dim-fill" style={{ width: `${appliedScore}%` }}></div>
                </div>
              </div>

              <div className="dim-item">
                <div className="dim-header">
                  <span>3. Problem-Solving Reasoning</span>
                  <span style={{ fontWeight: 700, color: '#ffffff' }}>{deepTechScore}%</span>
                </div>
                <div className="dim-track">
                  <div className="dim-fill" style={{ width: `${deepTechScore}%` }}></div>
                </div>
              </div>

              <div className="dim-item">
                <div className="dim-header">
                  <span>4. Explanation Clarity</span>
                  <span style={{ fontWeight: 700, color: '#ffffff' }}>{clarityDimScore}%</span>
                </div>
                <div className="dim-track">
                  <div className="dim-fill" style={{ width: `${clarityDimScore}%` }}></div>
                </div>
              </div>

              {behavioralScore !== null && behavioralScore !== undefined && (
                <div className="dim-item">
                  <div className="dim-header">
                    <span>5. Behavioral STAR Ownership</span>
                    <span style={{ fontWeight: 700, color: '#ffffff' }}>{behavioralScore}%</span>
                  </div>
                  <div className="dim-track">
                    <div className="dim-fill" style={{ width: `${behavioralScore}%` }}></div>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Question-By-Question Deep Dive */}
        <div className="deep-dive-section">
          <h2 className="section-title-bar">Question-by-Question Evaluation & Evidence</h2>

          {effectiveHistory.map((item, idx) => {
            const feedback = item.feedback || {};
            const isSkipped = Boolean(item.skipped || feedback.skipped);
            const stageTitle = STAGE_NAMES[idx] || `Stage ${idx + 1}`;
            const depthLevel = feedback.technical_depth_level ?? feedback.explanation_depth ?? feedback.depth_level;
            const star = feedback.star_analysis || feedback.star_breakdown || null;
            const qText = item.question_text || item.question || `Question ${idx + 1}`;

            return (
              <div key={idx} className="question-audit-card">
                <div className="qa-header-row">
                  <div className="qa-title-group">
                    <span className="qa-stage-tag">Question {idx + 1} — {stageTitle}</span>
                    <h3 className="qa-question-text">{qText}</h3>
                  </div>

                  <div className="qa-depth-badge">
                    {isSkipped ? 'Skipped' : (depthLevel ? `Depth Level ${depthLevel}/5` : 'Evaluated')}
                  </div>
                </div>

                {/* Candidate's response */}
                <div className="qa-response-box">
                  <strong style={{ color: '#ffffff' }}>Your Answer: </strong>
                  {isSkipped ? 'Skipped by candidate.' : item.answer}
                </div>

                {!isSkipped && (
                  <>
                    {/* Feedback grid: What went well vs What could improve */}
                    <div className="qa-feedback-grid">
                      <div className="feedback-subpanel">
                        <div className="feedback-subpanel-title">
                          <CheckCircle2 size={14} style={{ color: '#10b981' }} /> Key Strengths
                        </div>
                        <ul className="feedback-bullet-list">
                          {feedback.strengths && feedback.strengths.length > 0 ? (
                            feedback.strengths.map((str, sIdx) => <li key={sIdx}>{str}</li>)
                          ) : (
                            <li>No specific strengths highlighted for this response.</li>
                          )}
                        </ul>
                      </div>

                      <div className="feedback-subpanel">
                        <div className="feedback-subpanel-title">
                          <AlertTriangle size={14} style={{ color: '#f59e0b' }} /> Areas for Improvement
                        </div>
                        <ul className="feedback-bullet-list">
                          {feedback.improvements && feedback.improvements.length > 0 ? (
                            feedback.improvements.map((imp, iIdx) => <li key={iIdx}>{imp}</li>)
                          ) : (
                            <li>No additional improvement notes recorded.</li>
                          )}
                        </ul>
                      </div>
                    </div>

                    {/* Behavioral STAR Breakdown if present */}
                    {star && (item.question_type === 'behavioral' || item.question_type === 'situational' || star.star_score > 0) && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem', marginTop: '0.25rem' }}>
                        <span style={{ fontSize: '0.75rem', fontWeight: 700, textTransform: 'uppercase', color: '#8c8ca0' }}>
                          STAR Structure Analysis
                        </span>
                        <div className="star-indicator-grid">
                          <div className={`star-box ${star.situation ? 'met' : 'missing'}`}>
                            {star.situation ? <CheckCircle2 size={13} /> : <XCircle size={13} />} Situation
                          </div>
                          <div className={`star-box ${star.task ? 'met' : 'missing'}`}>
                            {star.task ? <CheckCircle2 size={13} /> : <XCircle size={13} />} Task
                          </div>
                          <div className={`star-box ${star.action ? 'met' : 'missing'}`}>
                            {star.action ? <CheckCircle2 size={13} /> : <XCircle size={13} />} Action
                          </div>
                          <div className={`star-box ${star.result ? 'met' : 'missing'}`}>
                            {star.result ? <CheckCircle2 size={13} /> : <XCircle size={13} />} Result
                          </div>
                        </div>
                      </div>
                    )}
                  </>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};

export default InterviewReport;
