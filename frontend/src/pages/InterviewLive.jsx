import React, { useState, useEffect, useRef } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../services/api';
import {
  Mic,
  MicOff,
  Loader2,
  Volume2,
  Clock,
  Send,
  AlertCircle,
} from 'lucide-react';
import { defaultVoiceEngine } from '../utils/voiceAnalytics';
import { defaultCameraEngine } from '../utils/cameraAnalytics';
import './InterviewLive.css';

const STAGES = [
  { id: 1, name: 'Fundamentals' },
  { id: 2, name: 'Applied Scenarios' },
  { id: 3, name: 'Deep Technical Probing' },
  { id: 4, name: 'System Architecture' },
  { id: 5, name: 'Behavioral STAR' },
];

const InterviewLive = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const sessionId =
    location.state?.session_id ||
    searchParams.get('sessionId') ||
    sessionStorage.getItem('active_interview_session_id') ||
    null;

  const [config, setConfig] = useState(
    location.state?.config || { role: 'Software Engineer', intensity: 5 }
  );
  const [maxQuestions, setMaxQuestions] = useState(
    parseInt(location.state?.config?.intensity, 10) || 5
  );

  const serverRecordingsAllowed = location.state?.recordings_enabled !== false;
  const initialConsent =
    serverRecordingsAllowed &&
    (location.state?.recordingConsent === true ||
      sessionStorage.getItem(`recording_consent_${sessionId}`) === 'true');
  const [recordingConsent, setRecordingConsent] = useState(initialConsent);

  const initialQuestion = location.state?.question || {
    id: 1,
    title: 'Question 1',
    description: 'Loading your interview session...',
    question: 'Loading your interview session...',
  };

  const [question, setQuestion] = useState(initialQuestion);
  const [sessionHistory, setSessionHistory] = useState([]);
  const [questionIndex, setQuestionIndex] = useState(1);
  const [userAnswer, setUserAnswer] = useState('');
  const [isListening, setIsListening] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [loadingNext, setLoadingNext] = useState(false);
  const [recovering, setRecovering] = useState(true);
  const [submitError, setSubmitError] = useState(null);
  const [isAiSpeaking, setIsAiSpeaking] = useState(false);

  // Behavioral Telemetry
  const [cameraActive, setCameraActive] = useState(false);
  const [liveWpm, setLiveWpm] = useState(0);
  const [liveFillers, setLiveFillers] = useState(0);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  const recognitionRef = useRef(null);
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const mediaRecorderRef = useRef(null);
  const recordedChunksRef = useRef([]);
  const isSubmittingRef = useRef(false);
  const submittedQidsRef = useRef(new Set());
  const usedVoiceForQuestionRef = useRef(false);

  // Timer interval while answering
  useEffect(() => {
    const timer = setInterval(() => {
      setElapsedSeconds((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!sessionId) {
      navigate('/interview/setup', { replace: true });
      return;
    }

    sessionStorage.setItem('active_interview_session_id', sessionId);
    setupSpeechRecognition();

    const bootstrapSession = async () => {
      let activeConsent = initialConsent;
      try {
        const session = await api.getInterviewSession(sessionId);
        if (session.status === 'completed') {
          sessionStorage.removeItem('active_interview_session_id');
          navigate(`/interview/report/${sessionId}`, { replace: true });
          return;
        }

        const questions = Array.isArray(session.questions) ? session.questions : [];
        const answers = Array.isArray(session.answers) ? session.answers : [];
        const state = session.interview_state || {};
        const totalTarget =
          parseInt(session.strategy?.total_questions || state.total_questions || questions.length, 10) || 5;

        setConfig({
          role: session.role || 'Software Engineer',
          experience: session.experience || 'Mid-Level',
          difficulty: session.difficulty || 'Medium',
          intensity: totalTarget,
        });
        setMaxQuestions(totalTarget);

        if (session.recordings_enabled === false) {
          activeConsent = false;
          setRecordingConsent(false);
        } else if (typeof state.recording_consent === 'boolean') {
          activeConsent = state.recording_consent;
          setRecordingConsent(activeConsent);
        }

        const restoredHistory = answers.map((ans, idx) => ({
          question_index: idx + 1,
          question: ans.question_text || ans.question || '',
          question_text: ans.question_text || ans.question || '',
          answer: ans.answer || '',
          skipped: Boolean(ans.skipped || ans.feedback?.skipped),
          feedback: ans.feedback || {},
          signals: ans.signals || {},
        }));
        setSessionHistory(restoredHistory);
        answers.forEach((a) => {
          if (a.question_id !== undefined && a.question_id !== null) {
            submittedQidsRef.current.add(String(a.question_id));
          }
        });

        const answeredCount = answers.length;
        if (answeredCount >= totalTarget) {
          try {
            await api.completeInterview(sessionId);
          } catch (completeErr) {
            // Report screen can retry completion if AI is temporarily unavailable
          }
          sessionStorage.removeItem('active_interview_session_id');
          navigate(`/interview/report/${sessionId}`, { replace: true });
          return;
        }

        let currentQ = questions[answeredCount];
        if (!currentQ) {
          const nextRes = await api.getNextQuestion({
            session_id: sessionId,
            current_index: Math.max(0, answeredCount - 1),
          });
          if (nextRes?.done) {
            await api.completeInterview(sessionId);
            sessionStorage.removeItem('active_interview_session_id');
            navigate(`/interview/report/${sessionId}`, { replace: true });
            return;
          }
          currentQ = nextRes?.question;
        }

        if (currentQ) {
          setQuestion(currentQ);
          setQuestionIndex(answeredCount + 1);
          const qText = currentQ.question || currentQ.description || currentQ.title;
          if (qText) speakText(qText);
        }
      } catch (err) {
        if (!location.state?.question) {
          sessionStorage.removeItem('active_interview_session_id');
          navigate('/interview/setup', { replace: true });
          return;
        }
        const qText = initialQuestion.question || initialQuestion.description || initialQuestion.title;
        if (qText) speakText(qText);
      } finally {
        setRecovering(false);
        await initHardwareAndAnalytics(activeConsent);
      }
    };

    bootstrapSession();

    return () => {
      window.speechSynthesis.cancel();
      defaultVoiceEngine.cleanup();
      defaultCameraEngine.stopSession();
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
        try {
          mediaRecorderRef.current.stop();
        } catch (e) {}
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
      }
    };
  }, []);

  const initHardwareAndAnalytics = async (allowRecording) => {
    let stream = null;
    let hasVideo = false;
    let hasAudio = false;

    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      hasVideo = stream.getVideoTracks().length > 0;
      hasAudio = stream.getAudioTracks().length > 0;
    } catch (err) {
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        hasAudio = stream.getAudioTracks().length > 0;
      } catch (audioErr) {
        stream = null;
      }
    }

    if (!stream) {
      setCameraActive(false);
      defaultCameraEngine.setPermissionDenied();
      defaultVoiceEngine.setPermissionDenied();
      return;
    }

    streamRef.current = stream;

    if (hasVideo && videoRef.current) {
      videoRef.current.srcObject = stream;
      setCameraActive(true);
      const loaded = await defaultCameraEngine.loadModels('/models');
      if (loaded && videoRef.current) {
        defaultCameraEngine.startSession(videoRef.current);
      } else {
        defaultCameraEngine.cameraAvailability = 'unavailable';
      }
    } else {
      setCameraActive(false);
      defaultCameraEngine.setPermissionDenied();
    }

    if (hasAudio) {
      await defaultVoiceEngine.initializeAudioMonitoring(stream);
    } else {
      defaultVoiceEngine.setPermissionDenied();
    }

    // Start MediaRecorder ONLY when user explicitly consented
    if (allowRecording && (hasVideo || hasAudio)) {
      try {
        const mimeType = MediaRecorder.isTypeSupported('video/webm;codecs=vp9')
          ? 'video/webm;codecs=vp9'
          : 'video/webm';
        const recorder = new MediaRecorder(stream, { mimeType });
        recordedChunksRef.current = [];
        recorder.ondataavailable = (event) => {
          if (event.data && event.data.size > 0) {
            recordedChunksRef.current.push(event.data);
          }
        };
        recorder.start(1000);
        mediaRecorderRef.current = recorder;
      } catch (recErr) {
        console.warn('MediaRecorder initialization warning:', recErr);
      }
    }
  };

  const finishAndUploadConsentedRecording = async () => {
    if (!recordingConsent) return null;

    return new Promise((resolve) => {
      const recorder = mediaRecorderRef.current;
      if (!recorder || recorder.state === 'inactive') {
        resolve(null);
        return;
      }

      recorder.onstop = async () => {
        try {
          if (!recordedChunksRef.current.length) {
            resolve(null);
            return;
          }
          const blob = new Blob(recordedChunksRef.current, { type: 'video/webm' });
          if (sessionId && blob.size > 0) {
            await api.uploadInterviewRecording(sessionId, blob, true);
          }
          resolve(blob);
        } catch (err) {
          console.error('Error uploading consented recording:', err);
          resolve(null);
        }
      };

      try {
        recorder.stop();
      } catch (err) {
        resolve(null);
      }
    });
  };

  useEffect(() => {
    const hudInterval = setInterval(() => {
      if (isListening && userAnswer.trim().length > 0 && defaultVoiceEngine.voiceAvailability === 'available') {
        const metrics = defaultVoiceEngine.computeMetrics(userAnswer, null, true);
        if (metrics.voice_available) {
          setLiveWpm(metrics.wpm);
          setLiveFillers(metrics.filler_word_count);
        }
      }
    }, 500);

    return () => clearInterval(hudInterval);
  }, [isListening, userAnswer]);

  const setupSpeechRecognition = () => {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) return;
    const recognition = new SpeechRecognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.onresult = (event) => {
      const transcript = Array.from(event.results)
        .map((result) => result[0].transcript)
        .join('');
      usedVoiceForQuestionRef.current = true;
      setUserAnswer(transcript);
    };
    recognitionRef.current = recognition;
  };

  const speakText = (text) => {
    if (!window.speechSynthesis) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = 1.0;
    utterance.pitch = 1.0;

    utterance.onstart = () => setIsAiSpeaking(true);
    utterance.onend = () => setIsAiSpeaking(false);
    utterance.onerror = () => setIsAiSpeaking(false);

    window.speechSynthesis.speak(utterance);
  };

  const toggleListening = () => {
    if (isListening) {
      recognitionRef.current?.stop();
      defaultVoiceEngine.stopSession();
      setIsListening(false);
    } else {
      window.speechSynthesis?.cancel();
      setIsAiSpeaking(false);
      try {
        if (!defaultVoiceEngine.startTime) {
          defaultVoiceEngine.startSession();
        } else {
          defaultVoiceEngine.isListening = true;
        }
        usedVoiceForQuestionRef.current = true;
        recognitionRef.current?.start();
        setIsListening(true);
      } catch (err) {
        setIsListening(false);
      }
    }
  };

  const submitCurrentAnswer = async ({ skipped = false } = {}) => {
    if (isSubmittingRef.current) return;

    if (isListening) {
      recognitionRef.current?.stop();
      defaultVoiceEngine.stopSession();
      setIsListening(false);
    } else {
      defaultVoiceEngine.stopSession();
    }

    const trimmedAnswer = userAnswer.trim();
    if (!skipped && !trimmedAnswer) {
      setSubmitError('Please enter or record an answer before submitting, or choose Skip.');
      return;
    }

    const currentQIndex = questionIndex;
    const qId = question.id ?? currentQIndex;
    const qIdStr = String(qId);

    isSubmittingRef.current = true;
    setSubmitting(true);
    setSubmitError(null);

    let voiceMetrics = {};
    let cameraMetrics = {};

    if (!skipped) {
      try {
        voiceMetrics = defaultVoiceEngine.computeMetrics(
          trimmedAnswer,
          null,
          usedVoiceForQuestionRef.current
        );
      } catch (e) {
        voiceMetrics = { voice_available: false };
      }

      try {
        cameraMetrics = defaultCameraEngine.computeMetrics();
      } catch (e) {
        cameraMetrics = { camera_available: false };
      }
    }

    const currentQText = question.question || question.description || question.title;
    const questionObj =
      typeof question === 'object' && question !== null
        ? { ...question, id: qId, question: currentQText }
        : { id: qId, question: currentQText, title: currentQText };

    const payload = {
      session_id: sessionId,
      question_id: qId,
      question: questionObj,
      skipped,
      answer: skipped ? '' : trimmedAnswer,
      signals: skipped ? {} : { voice: voiceMetrics, camera: cameraMetrics },
      context: {
        role: config.role,
        question_index: currentQIndex,
      },
    };

    try {
      // Strictly await evaluation persistence BEFORE requesting next question or completing
      let feedback = {};
      if (!submittedQidsRef.current.has(qIdStr)) {
        const evalResponse = await api.submitAnswer(payload);
        feedback = evalResponse?.feedback || {};
        submittedQidsRef.current.add(qIdStr);
      }

      const historyItem = {
        question_index: currentQIndex,
        question: currentQText,
        question_text: currentQText,
        answer: skipped ? '' : trimmedAnswer,
        skipped,
        feedback,
        signals: payload.signals,
      };

      const updatedHistory = [...sessionHistory, historyItem];
      setSessionHistory(updatedHistory);

      if (currentQIndex >= maxQuestions) {
        setLoadingNext(true);
        await finishAndUploadConsentedRecording();
        try {
          await api.completeInterview(sessionId);
        } catch (completeErr) {
          // Even if AI report synthesis temporarily fails, answers are persisted and Report screen offers retry
          console.warn('Final report synthesis deferred to report page:', completeErr);
        }
        sessionStorage.removeItem('active_interview_session_id');
        navigate(`/interview/report/${encodeURIComponent(sessionId)}`, {
          state: {
            history: updatedHistory,
            config,
            session_id: sessionId,
          },
        });
        return;
      }

      setLoadingNext(true);
      const nextResult = await api.getNextQuestion({
        session_id: sessionId,
        current_index: currentQIndex - 1,
        current_question_index: currentQIndex - 1,
      });

      const nextQ = nextResult?.question || nextResult?.data?.question;
      if (nextQ && !nextResult?.done) {
        setQuestion(nextQ);
        setQuestionIndex((prev) => prev + 1);
        setUserAnswer('');
        setElapsedSeconds(0);
        setLiveWpm(0);
        setLiveFillers(0);
        usedVoiceForQuestionRef.current = false;
        defaultVoiceEngine.startTime = null;
        defaultVoiceEngine.pauses = [];
        defaultVoiceEngine.totalSilenceDurationMs = 0;
        defaultCameraEngine.resetQuestionMetrics();

        const qText = nextQ.question || nextQ.description || nextQ.title;
        if (qText) speakText(qText);
      } else {
        await finishAndUploadConsentedRecording();
        try {
          await api.completeInterview(sessionId);
        } catch (completeErr) {
          console.warn('Final report synthesis deferred to report page:', completeErr);
        }
        sessionStorage.removeItem('active_interview_session_id');
        navigate(`/interview/report/${encodeURIComponent(sessionId)}`, {
          state: {
            history: updatedHistory,
            config,
            session_id: sessionId,
          },
        });
      }
    } catch (err) {
      console.error('Submit/Next error:', err);
      setSubmitError(
        err?.error ||
          err?.message ||
          'Could not submit response. Your answer is preserved — please retry.'
      );
    } finally {
      isSubmittingRef.current = false;
      setSubmitting(false);
      setLoadingNext(false);
    }
  };

  const handleSubmitAnswer = () => submitCurrentAnswer({ skipped: false });

  const handleSkip = () => {
    if (isSubmittingRef.current) return;
    if (window.confirm('Skip this question and proceed to the next stage?')) {
      submitCurrentAnswer({ skipped: true });
    }
  };

  const formatTimer = (seconds) => {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
  };

  const currentStageName = STAGES[Math.min(questionIndex - 1, STAGES.length - 1)].name;

  if (recovering) {
    return (
      <div className="interview-studio-page" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', color: '#ffffff' }}>
          <Loader2 size={20} className="spin" />
          <span>Restoring interview session...</span>
        </div>
      </div>
    );
  }

  return (
    <div className="interview-studio-page">
      <div className="studio-container">
        {/* Studio Top Bar */}
        <div className="studio-top-bar">
          <div className="studio-meta-group">
            <span className="studio-brand-tag">PREP AI</span>
            <span className="studio-role-title">{config.role}</span>
            <span className="studio-stage-pill">
              Stage {questionIndex} / {maxQuestions}: {currentStageName}
            </span>
          </div>

          <div className="studio-timer-box">
            <Clock size={14} />
            <span>{formatTimer(elapsedSeconds)}</span>
          </div>
        </div>

        {/* Main 2-Column Grid */}
        <div className="studio-main-grid">
          {/* Left: Question Prompt & Answer Workspace */}
          <div className="studio-workspace-col">
            {/* Interviewer Question Card */}
            <div className="interviewer-question-card">
              <div className="question-header-row">
                <span className="question-stage-label">Interviewer Question #{questionIndex}</span>
                {isAiSpeaking && (
                  <span className="speaker-indicator-badge">
                    <Volume2 size={13} /> Speaking...
                  </span>
                )}
              </div>

              <h2 className="question-text-content">
                {question.question || question.description || question.title}
              </h2>

              {question.intent && (
                <div className="question-intent-meta">
                  Intent: {question.intent}
                </div>
              )}
            </div>

            {/* Candidate Response Workspace */}
            <div className="candidate-response-card">
              <div className="response-card-header">
                <span className="response-label">Your Verbal / Written Response</span>
                {isListening && (
                  <div className="listening-pulse-indicator">
                    <div className="recording-dot"></div>
                    <span>Listening to microphone...</span>
                  </div>
                )}
              </div>

              {submitError && (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: '0.5rem',
                    padding: '0.65rem 0.85rem',
                    borderRadius: '8px',
                    background: 'rgba(239, 68, 68, 0.12)',
                    border: '1px solid rgba(239, 68, 68, 0.4)',
                    color: '#fca5a5',
                    fontSize: '0.82rem',
                    marginBottom: '0.5rem',
                  }}
                >
                  <AlertCircle size={15} style={{ flexShrink: 0 }} />
                  <span>{submitError}</span>
                </div>
              )}

              <textarea
                className="candidate-answer-textarea"
                placeholder="Speak clearly or type your structured response here..."
                value={userAnswer}
                onChange={(e) => {
                  setUserAnswer(e.target.value);
                  if (submitError) setSubmitError(null);
                }}
                disabled={submitting || loadingNext}
              />

              <div className="response-actions-toolbar">
                <button
                  type="button"
                  className={`mic-toggle-control ${isListening ? 'active' : ''}`}
                  onClick={toggleListening}
                  disabled={submitting || loadingNext}
                >
                  {isListening ? <MicOff size={15} /> : <Mic size={15} />}
                  <span>{isListening ? 'Stop Voice Input' : 'Voice Input'}</span>
                </button>

                <div className="submission-actions-group">
                  <button
                    type="button"
                    className="btn-skip-question"
                    onClick={handleSkip}
                    disabled={submitting || loadingNext}
                  >
                    Skip
                  </button>

                  <button
                    type="button"
                    className="btn-submit-answer"
                    onClick={handleSubmitAnswer}
                    disabled={submitting || loadingNext || (!userAnswer.trim() && !isListening)}
                  >
                    {submitting ? (
                      <>
                        <Loader2 size={14} className="spin" /> Evaluating...
                      </>
                    ) : loadingNext ? (
                      <>
                        <Loader2 size={14} className="spin" /> Next Question...
                      </>
                    ) : (
                      <>
                        <span>Submit Answer</span>
                        <Send size={13} />
                      </>
                    )}
                  </button>
                </div>
              </div>
            </div>
          </div>

          {/* Right: Camera Feed, Telemetry, and Stage Tracker */}
          <div className="studio-sidebar-col">
            {/* Small Camera Preview Box */}
            <div className="studio-camera-card">
              <div className="camera-header-status">
                <span>SIGNAL FEED</span>
                <span style={{ color: cameraActive ? '#34d399' : '#8c8ca0' }}>
                  {cameraActive
                    ? recordingConsent
                      ? '● Camera + Recording'
                      : '● Camera Active (Local)'
                    : '○ Offline'}
                </span>
              </div>
              <div className="camera-feed-container">
                {cameraActive ? (
                  <video ref={videoRef} autoPlay playsInline muted className="studio-video-element" />
                ) : (
                  <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', color: '#6a6a7c', fontSize: '0.8rem' }}>
                    Camera Offline (Typed Mode)
                  </div>
                )}
              </div>
            </div>

            {/* Live Delivery Telemetry */}
            <div className="studio-telemetry-panel">
              <h3 className="telemetry-heading">Live Telemetry</h3>
              <div className="telemetry-metrics-grid">
                <div className="metric-tile">
                  <span className="metric-val">{liveWpm}</span>
                  <span className="metric-lbl">Words / Min</span>
                </div>
                <div className="metric-tile">
                  <span className="metric-val">{liveFillers}</span>
                  <span className="metric-lbl">Fillers Count</span>
                </div>
              </div>
            </div>

            {/* 5-Stage Progression Tracker */}
            <div className="studio-stage-tracker">
              <h3 className="telemetry-heading">Interview Stages</h3>
              {STAGES.map((s) => {
                const isCurrent = s.id === questionIndex;
                const isDone = s.id < questionIndex;
                return (
                  <div
                    key={s.id}
                    className={`stage-tracker-item ${isCurrent ? 'active' : isDone ? 'completed' : ''}`}
                  >
                    <div className="stage-dot"></div>
                    <span>
                      {s.id}. {s.name}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default InterviewLive;
