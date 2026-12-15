import React, { useState, useEffect, useRef } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import {
  ArrowRight,
  Video,
  VideoOff,
  Mic,
  MicOff,
  ShieldCheck,
  Settings2,
} from 'lucide-react';
import { api } from '../services/api';
import './InterviewSession.css';

const InterviewSession = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const videoRef = useRef(null);
  const streamRef = useRef(null);

  const initialQuestion = location.state?.question || null;
  const initialConfig = location.state?.config || null;
  const resolvedSessionId =
    location.state?.session_id ||
    searchParams.get('sessionId') ||
    sessionStorage.getItem('active_interview_session_id') ||
    null;

  const [sessionId] = useState(resolvedSessionId);
  const [questionData, setQuestionData] = useState(initialQuestion);
  const [sessionConfig, setSessionConfig] = useState(initialConfig);

  const [cameraStatus, setCameraStatus] = useState('checking');
  const [micStatus, setMicStatus] = useState('checking');
  const [speechRecStatus, setSpeechRecStatus] = useState('checking');
  const [isChecking, setIsChecking] = useState(true);

  const [cameraOn, setCameraOn] = useState(true);
  const [micOn, setMicOn] = useState(true);

  // Explicit opt-in consent (unchecked by default) for optional .webm recording & upload
  const [recordingConsent, setRecordingConsent] = useState(false);
  const [recordingsEnabled, setRecordingsEnabled] = useState(
    typeof location.state?.recordings_enabled === 'boolean' ? location.state.recordings_enabled : true
  );

  useEffect(() => {
    if (!sessionId) {
      navigate('/interview/setup', { replace: true });
      return;
    }

    sessionStorage.setItem('active_interview_session_id', sessionId);

    const recoverSessionIfNeeded = async () => {
      if (typeof location.state?.recordings_enabled !== 'boolean') {
        try {
          const recCfg = await api.getRecordingConfig();
          if (typeof recCfg?.recordings_enabled === 'boolean') {
            setRecordingsEnabled(recCfg.recordings_enabled);
          }
        } catch (cfgErr) {
          // Default behavior stays non-blocking
        }
      }
      if (questionData && sessionConfig) return true;
      try {
        const session = await api.getInterviewSession(sessionId);
        if (typeof session.recordings_enabled === 'boolean') {
          setRecordingsEnabled(session.recordings_enabled);
        }
        if (session.status === 'completed') {
          navigate(`/interview/report/${sessionId}`, { replace: true });
          return false;
        }
        const questions = Array.isArray(session.questions) ? session.questions : [];
        const answers = Array.isArray(session.answers) ? session.answers : [];
        const nextIdx = Math.min(answers.length, Math.max(0, questions.length - 1));
        setQuestionData(questions[nextIdx] || null);
        setSessionConfig({
          role: session.role || 'Software Engineer',
          experience: session.experience || 'Mid-Level',
          difficulty: session.difficulty || 'Medium',
          intensity: session.strategy?.total_questions || questions.length || 5,
        });
        return true;
      } catch (err) {
        sessionStorage.removeItem('active_interview_session_id');
        navigate('/interview/setup', { replace: true });
        return false;
      }
    };

    const initDiagnostic = async () => {
      const ok = await recoverSessionIfNeeded();
      if (!ok) return;

      const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (SpeechRecognition) {
        setSpeechRecStatus('ready');
      } else {
        setSpeechRecStatus('unavailable');
      }

      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: true,
          audio: true,
        });

        streamRef.current = stream;
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
        }
        setCameraStatus('ready');
        setMicStatus('ready');
        setCameraOn(true);
        setMicOn(true);
      } catch (err) {
        try {
          const audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
          streamRef.current = audioStream;
          setCameraStatus('unavailable');
          setMicStatus('ready');
          setCameraOn(false);
          setMicOn(true);
        } catch (audioErr) {
          setCameraStatus('unavailable');
          setMicStatus('unavailable');
          setCameraOn(false);
          setMicOn(false);
        }
      } finally {
        setTimeout(() => {
          setIsChecking(false);
        }, 400);
      }
    };

    initDiagnostic();

    return () => {
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((track) => track.stop());
      }
    };
  }, [sessionId, navigate]);

  const toggleCamera = () => {
    if (streamRef.current) {
      const track = streamRef.current.getVideoTracks()[0];
      if (track) {
        track.enabled = !cameraOn;
        setCameraOn(!cameraOn);
      }
    }
  };

  const toggleMic = () => {
    if (streamRef.current) {
      const track = streamRef.current.getAudioTracks()[0];
      if (track) {
        track.enabled = !micOn;
        setMicOn(!micOn);
      }
    }
  };

  const startActualInterview = async () => {
    const canRecord =
      recordingsEnabled && (cameraStatus === 'ready' || micStatus === 'ready') && recordingConsent;
    try {
      await api.setRecordingConsent(sessionId, canRecord);
    } catch (err) {
      // Non-blocking: consent is also forwarded on upload-recording if consented
    }

    sessionStorage.setItem(`recording_consent_${sessionId}`, canRecord ? 'true' : 'false');

    navigate(`/interview/live?sessionId=${encodeURIComponent(sessionId)}`, {
      state: {
        question: questionData,
        config: sessionConfig,
        session_id: sessionId,
        recordingConsent: canRecord,
        recordings_enabled: recordingsEnabled,
      },
    });
  };

  const hardwareReadyForRecording = cameraStatus === 'ready' || micStatus === 'ready';

  return (
    <div className="diagnostic-lobby-page">
      <div className="diagnostic-grid">
        {/* Left Column: Camera Preview Box */}
        <div className="camera-preview-panel">
          <div className="preview-header-label">
            <Settings2 size={14} /> Hardware Diagnostic Preview
          </div>

          <div className="camera-preview-box">
            {cameraOn ? (
              <video ref={videoRef} autoPlay playsInline muted className="preview-video-element" />
            ) : (
              <div className="preview-muted-state">
                <div className="preview-avatar">P</div>
                <span style={{ fontSize: '0.8rem', fontWeight: 600 }}>
                  {cameraStatus === 'unavailable' ? 'Camera Not Connected' : 'Camera Feed Muted'}
                </span>
              </div>
            )}

            <div className="preview-controls-bar">
              <button
                type="button"
                className={`media-toggle-btn ${!cameraOn ? 'off' : ''}`}
                onClick={toggleCamera}
                title={cameraOn ? 'Mute Camera' : 'Enable Camera'}
              >
                {cameraOn ? <Video size={16} /> : <VideoOff size={16} />}
              </button>

              <button
                type="button"
                className={`media-toggle-btn ${!micOn ? 'off' : ''}`}
                onClick={toggleMic}
                title={micOn ? 'Mute Microphone' : 'Enable Microphone'}
              >
                {micOn ? <Mic size={16} /> : <MicOff size={16} />}
              </button>
            </div>
          </div>
        </div>

        {/* Right Column: Diagnostic Status Card */}
        <div className="diagnostic-status-card">
          <div>
            <h2 className="diagnostic-card-title">Pre-Flight Readiness Check</h2>
            <p style={{ fontSize: '0.85rem', color: '#8c8ca0', margin: '0.35rem 0 0 0' }}>
              Verifying audio/video streams and backend session connectivity.
            </p>
          </div>

          <div className="diagnostic-checklist">
            {/* Camera */}
            <div className="checklist-row">
              <div className="checklist-label-group">
                <Video size={16} style={{ color: '#7c5cfc' }} />
                <span>Webcam & Framing</span>
              </div>
              <span className={`checklist-badge ${cameraStatus}`}>
                {cameraStatus === 'ready' ? '● Ready' : cameraStatus === 'checking' ? 'Checking...' : '○ Optional'}
              </span>
            </div>

            {/* Microphone */}
            <div className="checklist-row">
              <div className="checklist-label-group">
                <Mic size={16} style={{ color: '#7c5cfc' }} />
                <span>Microphone & Audio</span>
              </div>
              <span className={`checklist-badge ${micStatus}`}>
                {micStatus === 'ready' ? '● Ready' : micStatus === 'checking' ? 'Checking...' : '○ Typed Fallback'}
              </span>
            </div>

            {/* Speech Recognition */}
            <div className="checklist-row">
              <div className="checklist-label-group">
                <Settings2 size={16} style={{ color: '#7c5cfc' }} />
                <span>Speech Recognition</span>
              </div>
              <span className={`checklist-badge ${speechRecStatus}`}>
                {speechRecStatus === 'ready' ? '● Active' : '○ Typed Fallback'}
              </span>
            </div>

            {/* Backend Session */}
            <div className="checklist-row">
              <div className="checklist-label-group">
                <ShieldCheck size={16} style={{ color: '#10b981' }} />
                <span>AI Interviewer Session</span>
              </div>
              <span className="checklist-badge ready">
                ● Connected
              </span>
            </div>
          </div>

          {/* Explicit Opt-In Recording Consent or Disabled Notice */}
          {recordingsEnabled ? (
            <label
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: '0.6rem',
                padding: '0.75rem',
                borderRadius: '8px',
                background: 'rgba(124, 92, 252, 0.08)',
                border: '1px solid rgba(124, 92, 252, 0.25)',
                fontSize: '0.78rem',
                color: '#d1d1e0',
                cursor: hardwareReadyForRecording ? 'pointer' : 'not-allowed',
                opacity: hardwareReadyForRecording ? 1 : 0.6,
              }}
            >
              <input
                type="checkbox"
                checked={recordingConsent}
                disabled={!hardwareReadyForRecording}
                onChange={(e) => setRecordingConsent(e.target.checked)}
                style={{ marginTop: '2px' }}
              />
              <span>
                <strong>Optional Session Recording Consent:</strong> Record my interview video/audio (.webm) and upload it privately to my PrepAI account for self-review (retained up to 30 days or until deleted). Leave unchecked for local-only delivery metrics with zero media upload.
              </span>
            </label>
          ) : (
            <div
              style={{
                padding: '0.75rem',
                borderRadius: '8px',
                background: 'rgba(148, 163, 184, 0.08)',
                border: '1px solid rgba(148, 163, 184, 0.25)',
                fontSize: '0.78rem',
                color: '#cbd5e1',
              }}
            >
              <strong>Local-Only Telemetry Mode:</strong> Server-side session video/audio recording is disabled for this deployment. Your interview runs normally using local browser delivery analytics with zero media upload.
            </div>
          )}

          <p className="hardware-reassurance-note">
            Note: If camera or microphone permissions are not granted, you can answer questions directly via the typed response box without score penalties.
          </p>

          <button
            type="button"
            className="btn-launch-interview"
            onClick={startActualInterview}
            disabled={isChecking || !questionData}
          >
            <span>Enter Live Interview Studio</span>
            <ArrowRight size={15} />
          </button>
        </div>
      </div>
    </div>
  );
};

export default InterviewSession;
