import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import Editor from '@monaco-editor/react';
import { api } from '../services/api';
import { 
  Terminal, 
  Play, 
  CheckCircle, 
  Code, 
  Award, 
  RotateCcw, 
  Loader2, 
  ChevronLeft,
  ArrowRight,
  Database,
  Cpu,
  BrainCircuit,
  Zap,
  Layout,
  MessageSquare,
  Search,
  Filter,
  Trophy,
  Medal
} from 'lucide-react';
import './CodingDojo.css';

const SUPPORTED_LANGUAGES = {
  python: 'Python 3',
  javascript: 'JavaScript',
  java: 'Java',
  cpp: 'C++'
};

export const extractCodingError = (err) => {
  const payload = err?.response?.data && typeof err.response.data === 'object' ? err.response.data : err;
  const status = err?.response?.status ?? payload?.status ?? null;
  const backendError =
    (typeof payload?.error === 'string' && payload.error.trim()) ||
    (typeof payload?.message === 'string' && payload.message.trim()) ||
    '';

  if (status === 429 || payload?.rate_limited === true) {
    return backendError || 'Code execution rate limit exceeded. Please wait and try again.';
  }
  if (status === 504 || payload?.execution_timeout === true) {
    return backendError || 'Code execution timed out waiting for sandbox results. Please try again.';
  }
  if (payload?.sandbox_unavailable === true) {
    return backendError || 'Code execution sandbox is temporarily unavailable. Please try again shortly.';
  }
  if (payload?.ai_unavailable === true || status === 503) {
    return backendError || 'AI code evaluation is temporarily unavailable. Please try again shortly.';
  }
  if (payload?.networkError || (!status && !err?.response)) {
    return backendError && backendError !== 'Server error'
      ? `Network error: ${backendError}. Please verify backend connectivity.`
      : 'Unable to reach the server. Please check your connection and try again.';
  }
  if (backendError) {
    return backendError;
  }
  return 'Code evaluation failed. Please review your submission and try again.';
};

const parseMetricScore = (val) => {
  if (val === null || val === undefined || typeof val === 'boolean') return null;
  if (typeof val === 'number') {
    return Number.isFinite(val) ? Math.max(0, Math.min(10, Math.round(val))) : null;
  }
  if (typeof val === 'string' && val.trim()) {
    const parsed = Number(val.trim());
    return Number.isFinite(parsed) ? Math.max(0, Math.min(10, Math.round(parsed))) : null;
  }
  return null;
};

const parseNonNegativeInt = (val) => {
  if (val === null || val === undefined || typeof val === 'boolean') return null;
  const num = Number(val);
  return Number.isInteger(num) && num >= 0 ? num : null;
};

const parseNonNegativeFloat = (val) => {
  if (val === null || val === undefined || typeof val === 'boolean') return null;
  const num = Number(val);
  return Number.isFinite(num) && num >= 0 ? num : null;
};

export const normalizeCodingResult = (raw) => {
  if (!raw || typeof raw !== 'object') return null;
  const rawList = Array.isArray(raw.suggestions)
    ? raw.suggestions
    : (Array.isArray(raw.improvements) ? raw.improvements : []);
  const suggestions = rawList
    .filter((item) => typeof item === 'string' || typeof item === 'number')
    .map((item) => String(item).trim())
    .filter(Boolean);

  return {
    success: Boolean(raw.success),
    execution_status: typeof raw.execution_status === 'string' ? raw.execution_status : null,
    passed_tests: parseNonNegativeInt(raw.passed_tests),
    total_tests: parseNonNegativeInt(raw.total_tests),
    compilation_error: typeof raw.compilation_error === 'string' && raw.compilation_error.trim() ? raw.compilation_error : null,
    runtime_error: typeof raw.runtime_error === 'string' && raw.runtime_error.trim() ? raw.runtime_error : null,
    timed_out: Boolean(raw.timed_out),
    execution_time_s: parseNonNegativeFloat(raw.execution_time_s),
    memory_kb: parseNonNegativeInt(raw.memory_kb),
    test_results: Array.isArray(raw.test_results) ? raw.test_results : [],
    ai_feedback_available: raw.ai_feedback_available !== undefined
      ? Boolean(raw.ai_feedback_available)
      : Boolean(typeof raw.feedback === 'string' && raw.feedback.trim()),
    clarity_score: parseMetricScore(raw.clarity_score ?? raw.clarity),
    confidence_score: parseMetricScore(raw.confidence_score ?? raw.confidence),
    feedback: typeof raw.feedback === 'string' ? raw.feedback.trim() : '',
    suggestions,
  };
};

export const CodingResultsView = ({ result, submissionError }) => {
  if (submissionError) {
    return (
      <div className="results-view fade-in">
        <div className="status-banner failure">
          <RotateCcw size={28}/>
          <div>
            <h3>Evaluation Unavailable</h3>
            <p>{submissionError}</p>
          </div>
        </div>
      </div>
    );
  }
  if (!result) return null;

  const hasExecution = result.total_tests !== null || result.execution_status !== null;
  let bannerTitle = result.success ? 'AI Review Passed' : 'Revision Suggested';
  let bannerDetail = result.success
    ? 'Static AI logic review passed (no live runtime test execution occurred).'
    : 'Static AI review identified potential logic or edge-case issues.';

  if (hasExecution) {
    const passed = result.passed_tests ?? 0;
    const total = result.total_tests ?? 0;
    if (result.success) {
      bannerTitle = `All Tests Passed (${passed}/${total})`;
      bannerDetail = 'Verified against hosted Judge0 test cases.';
    } else if (result.execution_status === 'compilation_error') {
      bannerTitle = 'Compilation Error';
      bannerDetail = 'Your code failed to compile in the Judge0 sandbox.';
    } else if (result.execution_status === 'time_limit_exceeded' || result.timed_out) {
      bannerTitle = 'Time Limit Exceeded';
      bannerDetail = `Passed ${passed}/${total} test cases before exceeding execution time limits.`;
    } else if (result.execution_status === 'runtime_error') {
      bannerTitle = 'Runtime Error';
      bannerDetail = `Passed ${passed}/${total} test cases; execution terminated with a runtime error.`;
    } else {
      bannerTitle = `Tests Failed (${passed}/${total})`;
      bannerDetail = 'One or more test cases produced unexpected output.';
    }
  }

  return (
    <div className="results-view fade-in">
      <div className={`status-banner ${result.success ? 'success' : 'failure'}`}>
        {result.success ? <CheckCircle size={28}/> : <RotateCcw size={28}/>}
        <div>
          <h3>{bannerTitle}</h3>
          <p>{bannerDetail}</p>
        </div>
      </div>

      <div className="metrics-grid">
        {hasExecution && (
          <>
            <div className="metric-card">
              <span className="m-label">TEST_CASES</span>
              <span className="m-val">
                {result.passed_tests !== null && result.total_tests !== null
                  ? `${result.passed_tests}/${result.total_tests}`
                  : 'N/A'}
              </span>
            </div>
            <div className="metric-card">
              <span className="m-label">EXECUTION_TIME</span>
              <span className="m-val">
                {result.execution_time_s !== null ? `${result.execution_time_s.toFixed(3)}s` : 'N/A'}
              </span>
            </div>
          </>
        )}
         <div className="metric-card">
            <span className="m-label">LOGIC_SCORE</span>
            <span className="m-val">{result.clarity_score !== null ? `${result.clarity_score}/10` : 'N/A'}</span>
         </div>
         <div className="metric-card">
            <span className="m-label">EFFICIENCY</span>
            <span className="m-val">{result.confidence_score !== null ? `${result.confidence_score}/10` : 'N/A'}</span>
         </div>
      </div>

      {result.compilation_error && (
        <div className="example-box">
          <h4>COMPILATION ERROR</h4>
          <pre>{result.compilation_error}</pre>
        </div>
      )}

      {result.runtime_error && (
        <div className="example-box">
          <h4>RUNTIME ERROR</h4>
          <pre>{result.runtime_error}</pre>
        </div>
      )}

      {result.test_results.length > 0 && (
        <div className="improvements-list">
          <h4>TEST CASE RESULTS</h4>
          {result.test_results.map((tc, i) => (
            <div key={i} className="imp-item">
              <CheckCircle size={14} className={tc.passed ? 'text-green-400' : 'text-red-400'} />
              <span>
                Case #{tc.case ?? i + 1} ({tc.hidden ? 'Hidden' : 'Sample'}): {tc.status || (tc.passed ? 'Passed' : 'Failed')}
              </span>
            </div>
          ))}
        </div>
      )}

      <div className="improvements-list">
        <h4>SUGGESTED OPTIMIZATIONS (ADVISORY AI)</h4>
        {result.suggestions.length > 0 ? (
          result.suggestions.map((imp, i) => (
            <div key={i} className="imp-item">
               <Zap size={14} className="text-indigo"/>
               <span>{imp}</span>
            </div>
          ))
        ) : (
          <div className="imp-item">
            <span>No additional optimizations suggested.</span>
          </div>
        )}
      </div>
    </div>
  );
};

const getBoilerplate = (lang, challenge) => {
  if (!challenge) return '';
  if (lang === 'python') return challenge.starter_code;
  if (lang === 'javascript') return `// JavaScript solution for: ${challenge.title}\n\nfunction solution() {\n    \n}`;
  if (lang === 'java') return `// Java solution for: ${challenge.title}\n\nclass Solution {\n    public void method() {\n        \n    }\n}`;
  if (lang === 'cpp') return `// C++ solution for: ${challenge.title}\n\n#include <iostream>\n\nint main() {\n    \n    return 0;\n}`;
  return '';
};

const CodingDojo = () => {
  const navigate = useNavigate();
  const [view, setView] = useState('selection'); // 'selection' or 'solver'
  const [loading, setLoading] = useState(true);
  const [challenges, setChallenges] = useState([]);
  const [selectedChallenge, setSelectedChallenge] = useState(null);
  const [language, setLanguage] = useState('python');
  const [code, setCode] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [actionType, setActionType] = useState(null);
  const [result, setResult] = useState(null);
  const [submissionError, setSubmissionError] = useState(null);
  const [activeTab, setActiveTab] = useState('description');

  const [searchQuery, setSearchQuery] = useState('');
  const [filterDifficulty, setFilterDifficulty] = useState('All');

  const [showLeaderboard, setShowLeaderboard] = useState(false);
  const [leaderboardData, setLeaderboardData] = useState([]);
  const [leaderboardLoading, setLeaderboardLoading] = useState(false);

  const fetchLeaderboard = async () => {
    setLeaderboardLoading(true);
    try {
      const res = await api.client.get("/api/coding/leaderboard");
      setLeaderboardData(res.data);
    } catch (err) {
      console.error("Leaderboard Fetch Error:", err);
    } finally {
      setLeaderboardLoading(false);
    }
  };

  useEffect(() => {
    if (showLeaderboard) {
      fetchLeaderboard();
    }
  }, [showLeaderboard]);

  const filteredChallenges = challenges.filter((c, i) => {
    const challengeNumber = (i + 1).toString();
    const searchLower = searchQuery.toLowerCase().trim();
    const matchesSearch = c.title.toLowerCase().includes(searchLower) || challengeNumber === searchLower;
    const matchesDifficulty = filterDifficulty === 'All' || c.difficulty === filterDifficulty;
    return matchesSearch && matchesDifficulty;
  });


  // Fetch initial challenge list
  useEffect(() => {
    const fetchChallenges = async () => {
      try {
        const res = await api.client.get("/api/coding/challenges");
        setChallenges(res.data);
      } catch (err) {
        console.error("Dojo Load Error:", err);
      } finally {
        setLoading(false);
      }
    };
    fetchChallenges();
  }, []);

  const handleSelectChallenge = (challenge) => {
    setSelectedChallenge(challenge);
    setCode(getBoilerplate(language, challenge));
    setView('solver');
    setResult(null);
    setSubmissionError(null);
    setActiveTab('description');
  };

  const handleExecute = async (action) => {
    if (!code || !code.trim()) {
      setSubmissionError('Please write some code before running an evaluation.');
      setActiveTab('results');
      return;
    }

    setSubmitting(true);
    setActionType(action);
    setSubmissionError(null);
    try {
      const res = await api.client.post("/api/coding/submit", {
        challenge_id: selectedChallenge.id,
        code: code,
        language: language,
        action: action
      });
      const normalized = normalizeCodingResult(res.data);
      setResult(normalized);
      setActiveTab('results');
      if (action === 'submit' && normalized?.success) {
        fetchLeaderboard();
      }
    } catch (err) {
      setSubmissionError(extractCodingError(err));
      setResult(null);
      setActiveTab('results');
    } finally {
      setSubmitting(false);
      setActionType(null);
    }
  };

  if (loading) {
    return (
      <div className="dojo-skeleton">
        {/* Header skeleton */}
        <div className="dojo-sk-header">
          <div className="sk-block dojo-sk-pill"></div>
          <div className="sk-block dojo-sk-title"></div>
          <div className="sk-block dojo-sk-sub"></div>
          <div className="sk-block dojo-sk-toggle"></div>
        </div>
        {/* Challenge card skeletons */}
        <div className="dojo-sk-grid">
          {[...Array(6)].map((_, i) => (
            <div key={i} className="sk-block dojo-sk-card"></div>
          ))}
        </div>
      </div>
    );
  }

  // --- SELECTION VIEW ---
  if (view === 'selection') {
    return (
      <div className="dojo-root selection-view fade-in">
        <div className="selection-header">
           <div className="brand-pill-light"><Code size={14}/> CODING_DOJO</div>

           <h1>Choose Your Challenge</h1>
           <p className="subtitle">Master advanced algorithms and machine learning fundamentals from scratch.</p>

           <div className="dojo-view-toggle mt-6">
             <button 
               className={`toggle-btn ${!showLeaderboard ? 'active' : ''}`}
               onClick={() => setShowLeaderboard(false)}
             >
               <Code size={16}/> CHALLENGES
             </button>
             <button 
               className={`toggle-btn ${showLeaderboard ? 'active' : ''}`}
               onClick={() => setShowLeaderboard(true)}
             >
               <Trophy size={16}/> LEADERBOARD
             </button>
           </div>
        </div>

        {showLeaderboard ? (
          <div className="leaderboard-container glass-panel fade-in">
            {leaderboardLoading ? (
              <div className="text-center p-8 text-muted"><Loader2 className="spin" size={24}/></div>
            ) : leaderboardData.length === 0 ? (
              <div className="empty-state text-muted text-center p-8">No leaderboard data available yet. Be the first to solve a challenge!</div>
            ) : (
              <div className="table-responsive">
                <table className="leaderboard-table">
                  <thead>
                    <tr>
                      <th>RANK</th>
                      <th>WARRIOR</th>
                      <th>CHALLENGES SOLVED</th>
                      <th>TOTAL SCORE</th>
                    </tr>
                  </thead>
                  <tbody>
                    {leaderboardData.map((user, index) => (
                      <tr key={index} className={index < 3 ? `top-rank rank-${index + 1}` : ''}>
                        <td className="rank-cell">
                          {index === 0 ? <Medal size={20} className="text-gold"/> : 
                           index === 1 ? <Medal size={20} className="text-silver"/> : 
                           index === 2 ? <Medal size={20} className="text-bronze"/> : 
                           `#${index + 1}`}
                        </td>
                        <td className="name-cell">{user.name}</td>
                        <td>{user.challenges_solved}</td>
                        <td className="score-cell">{user.score} PTS</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : (
          <>
            <div className="dojo-filters-container">
          <div className="search-bar glass-panel">
            <Search size={18} className="text-muted"/>
            <input 
              type="text" 
              placeholder="Search challenges (e.g. Binary Search)..." 
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="search-input"
            />
          </div>
          <div className="difficulty-filters glass-panel">
            <Filter size={16} className="text-muted" style={{ marginRight: '8px' }}/>
            {['All', 'Easy', 'Medium', 'Hard'].map(diff => (
              <button 
                key={diff} 
                className={`diff-btn ${filterDifficulty === diff ? 'active' : ''}`}
                onClick={() => setFilterDifficulty(diff)}
              >
                {diff}
              </button>
            ))}
          </div>
        </div>

        <div className="challenge-grid">
          {filteredChallenges.length === 0 ? (
            <div className="empty-state text-muted" style={{ padding: '40px', textAlign: 'center', gridColumn: '1/-1' }}>
               No challenges found matching your criteria.
            </div>
          ) : filteredChallenges.map((challenge) => {
            const index = challenges.findIndex(c => c.id === challenge.id) + 1;
            return (
            <div 
              key={challenge.id} 
              className="challenge-card glass-panel-hover"
              onClick={() => handleSelectChallenge(challenge)}
            >
              <div className="card-top">
                <div className={`difficulty-indicator ${challenge.difficulty.toLowerCase()}`}>
                  {challenge.difficulty}
                </div>
                <div className="tech-icon">
                  {challenge.id.startsWith('ml') ? <Cpu size={18}/> : <Database size={18}/>}
                </div>
              </div>
              <h3>{index}. {challenge.title}</h3>
              <p>{challenge.description.substring(0, 80)}...</p>
              <div className="card-footer">
                 <div className="points-tag"><Zap size={12}/> 500 PTS</div>
                 <div className="enter-btn">ENTER <ArrowRight size={14}/></div>
              </div>
            </div>
          )})}
            </div>
          </>
        )}
      </div>
    );
  }

  // --- SOLVER VIEW ---
  const selectedIndex = challenges.findIndex(c => c.id === selectedChallenge?.id) + 1;
  
  return (
    <div className="dojo-root solver-view fade-in">
      <div className="solver-nav">
        <button className="back-btn" onClick={() => setView('selection')}>
           <ChevronLeft size={18}/> BACK TO DOJO
        </button>
        <div className="challenge-mini-info">
           <span className="mini-title">{selectedIndex}. {selectedChallenge.title}</span>
           <span className={`mini-diff ${selectedChallenge.difficulty.toLowerCase()}`}>
             {selectedChallenge.difficulty}
           </span>
        </div>
        <div className="solver-actions-top" style={{ display: 'flex', gap: '12px' }}>
           <button 
              className="btn btn-secondary" 
              style={{ padding: 'var(--space-2) var(--space-4)', fontSize: 'var(--text-small)' }}
              onClick={() => handleExecute('run')} 
              disabled={submitting || selectedChallenge.execution_available === false}
           >
              {submitting && actionType === 'run' ? <Loader2 size={16} className="spin"/> : <Terminal size={16}/>}
              {submitting && actionType === 'run' ? "CHECKING..." : "RUN CODE"}
           </button>
           <button 
              className="btn btn-primary" 
              style={{ padding: 'var(--space-2) var(--space-4)', fontSize: 'var(--text-small)' }}
              onClick={() => handleExecute('submit')} 
              disabled={submitting || selectedChallenge.execution_available === false}
           >
              {submitting && actionType === 'submit' ? <Loader2 size={16} className="spin"/> : <Play size={16}/>}
              {submitting && actionType === 'submit' ? "SUBMITTING..." : "SUBMIT"}
           </button>
        </div>
      </div>

      <div className="solver-layout">
        {/* LEFT PANEL: PROBLEM & RESULTS */}
        <div className="problem-panel-improved glass-panel">
          <div className="tab-switcher">
            <button 
              className={activeTab === 'description' ? 'active' : ''} 
              onClick={() => setActiveTab('description')}
            >
              <Layout size={14}/> PROBLEM
            </button>
            <button 
              className={activeTab === 'results' ? 'active' : ''} 
              onClick={() => setActiveTab('results')}
              disabled={!result && !submissionError}
            >
              <CheckCircle size={14}/> RESULTS
            </button>
            <button 
              className={activeTab === 'feedback' ? 'active' : ''} 
              onClick={() => setActiveTab('feedback')}
              disabled={!result}
            >
              <MessageSquare size={14}/> AI FEEDBACK
            </button>
          </div>

          <div className="panel-content">
            {activeTab === 'description' && (
              <div className="description-view fade-in">
                <h2>{selectedIndex}. {selectedChallenge.title}</h2>
                {selectedChallenge.execution_available === false && (
                  <div className="problem-meta-box">
                    <h4>SANDBOX STATUS</h4>
                    <p>Automated Judge0 test cases are not yet verified for this challenge. Judged submission is currently unavailable.</p>
                  </div>
                )}
                <div className="problem-text">{selectedChallenge.description}</div>
                
                {selectedChallenge.constraints && (
                  <div className="problem-meta-box">
                    <h4>CONSTRAINTS</h4>
                    <ul>
                      {selectedChallenge.constraints.map((c, i) => <li key={i}>{c}</li>)}
                    </ul>
                  </div>
                )}

                <div className="example-box">
                  <h4>SAMPLE INPUT</h4>
                  <pre>{selectedChallenge.sample_input}</pre>
                  <h4>SAMPLE OUTPUT</h4>
                  <pre>{selectedChallenge.sample_output}</pre>
                </div>
              </div>
            )}

            {activeTab === 'results' && (
              <CodingResultsView result={result} submissionError={submissionError} />
            )}

            {activeTab === 'feedback' && result && (
              <div className="feedback-view fade-in">
                 <div className="ai-head">
                    <Award size={20}/> 
                    <span>AI ARCHITECT REVIEW</span>
                 </div>
                 <p className="detailed-feedback">{result.feedback}</p>
              </div>
            )}
          </div>
        </div>

        {/* RIGHT PANEL: MONACO EDITOR */}
        <div className="editor-panel-improved glass-panel">
          <div className="editor-controls">
             <div className="ec-left">
                <select 
                  className="lang-select" 
                  value={language}
                  onChange={(e) => {
                    const newLang = e.target.value;
                    setLanguage(newLang);
                    setCode(getBoilerplate(newLang, selectedChallenge));
                  }}
                >
                  {Object.entries(SUPPORTED_LANGUAGES).map(([val, label]) => (
                    <option key={val} value={val}>{label}</option>
                  ))}
                </select>
             </div>
             <button className="reset-code" onClick={() => setCode(getBoilerplate(language, selectedChallenge))}>
                <RotateCcw size={14}/> RESET
             </button>
          </div>
          
          <div className="monaco-wrapper">
             <Editor
               height="100%"
               language={language}
               theme="vs-dark"
               value={code}
               onChange={(val) => setCode(val ?? '')}
               options={{
                 fontSize: 14,
                 minimap: { enabled: false },
                 scrollBeyondLastLine: false,
                 automaticLayout: true,
                 padding: { top: 20 },
                 fontFamily: "'Fira Code', monospace",
                 smoothScrolling: true,
                 cursorBlinking: "expand"
               }}
             />
          </div>
        </div>
      </div>
    </div>
  );
};

export default CodingDojo;
