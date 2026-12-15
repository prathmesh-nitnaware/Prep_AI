
import axios from "axios";

/**
 * BASE URL SWITCHER
 * Swaps between local development and production Render deployment.
 */
const getApiUrl = () => {
  if (import.meta.env.VITE_API_URL) return import.meta.env.VITE_API_URL;
  if (typeof window !== "undefined" && (window.location.port === "5173" || window.location.port === "5174")) {
    return "http://localhost:5000";
  }
  return "";
};

export const getWebSocketUrl = (path = "/api/v1/interview/stream") => {
  if (typeof window === "undefined") return "";
  const isHttps = window.location.protocol === "https:";
  const protocol = isHttps ? "wss:" : "ws:";
  const host = window.location.host;
  if (window.location.port === "5173" || window.location.port === "5174") {
    return `ws://localhost:5000${path}`;
  }
  return `${protocol}//${host}${path}`;
};

const API_URL = getApiUrl();


/**
 * AXIOS CLIENT CONFIGURATION
 */
const apiClient = axios.create({
  baseURL: API_URL,
  timeout: 60000,
  headers: {
    "Content-Type": "application/json",
  },
});

/**
 * AUTH INTERCEPTOR
 * Automatically attaches the JWT Bearer token to every request if it exists.
 */
apiClient.interceptors.request.use(
  (config) => {
    const token = typeof localStorage !== "undefined" ? localStorage.getItem("token") : null;
    if (token && token !== "undefined" && token !== "null") {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

/**
 * RESPONSE INTERCEPTOR
 * Handles automatic logout if the backend returns a 401 Unauthorized (token expired).
 */
apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status ?? null;

    if (status === 401) {
      console.warn("Session expired. Logging out.");
      if (typeof localStorage !== "undefined") {
        localStorage.removeItem("token");
        localStorage.removeItem("user");
      }
      if (typeof window !== "undefined") {
        window.location.href = "/login";
      }
    }

    const msg = error.response?.data?.error || error.response?.data?.message || error.message || "An unexpected error occurred.";
    if (typeof document !== "undefined") {
      const banner = document.createElement("div");
      banner.style.cssText = "position:fixed; top:20px; right:20px; background:#ef4444; color:white; padding:12px 24px; border-radius:6px; z-index:9999; box-shadow:0 4px 6px rgba(0,0,0,0.1); font-family:sans-serif; transition: opacity 0.3s;";
      banner.innerText = msg;
      document.body.appendChild(banner);
      setTimeout(() => {
        banner.style.opacity = '0';
        setTimeout(() => banner.remove(), 300);
      }, 5000);
    }

    if (!error.response) {
      return Promise.reject({
        message: error.message || "Unable to connect to the server.",
        networkError: true,
        status: null,
      });
    }

    const data = error.response.data;
    if (data && typeof data === "object" && !Array.isArray(data)) {
      return Promise.reject({ ...data, status });
    }

    return Promise.reject({
      message: typeof data === "string" && data.trim() ? data : (error.message || "Server error"),
      status,
    });
  }
);

// ==========================================
// API ACTIONS
// ==========================================

export const api = {
  /**
   * AUTHENTICATION
   */
  loginUser: async (credentials) => {
    const res = await apiClient.post("/api/auth/login", credentials);
    if (res.data.token) {
      localStorage.setItem("token", res.data.token);
      localStorage.setItem("user", JSON.stringify(res.data.user));
    }
    return res.data;
  },

  registerUser: async (userData) => {
    const res = await apiClient.post("/api/auth/signup", userData);
    return res.data;
  },

  loginWithGoogle: async (googlePayload) => {
    const res = await apiClient.post("/api/auth/google", googlePayload);
    if (res.data.token) {
      localStorage.setItem("token", res.data.token);
      localStorage.setItem("user", JSON.stringify(res.data.user));
    }
    return res.data;
  },

  /**
   * RESUME VAULT (Persistent MongoDB Storage)
   * Stores the resume once for use across all AI modules.
   */
  uploadProfileResume: async (file) => {
    const formData = new FormData();
    formData.append("resume", file);
    const res = await apiClient.post("/api/profile/resume/upload", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return res.data;
  },

  /**
   * INTERVIEW RESUME UPLOAD 
   * (Alias for scoreResume used in the setup screen)
   */
  uploadResumeForInterview: async (file) => {
    const formData = new FormData();
    formData.append("resume", file);
    const res = await apiClient.post("/api/resume/score", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return res.data;
  },

  /**
   * RESUME SCORING (ATS Optimizer)
   */
  scoreResume: async (formData) => {
    const res = await apiClient.post("/api/resume/score", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return res.data;
  },

  /**
   * CODING DOJO (HackerRank logic)
   * Fetches curated challenges from the coding routes.
   */
  getChallenges: async () => {
    const res = await apiClient.get("/api/coding/challenges");
    return res.data;
  },

  getSingleChallenge: async (id) => {
    const res = await apiClient.get(`/api/coding/challenge/${id}`);
    return res.data;
  },

  /**
   * MOCK INTERVIEW SESSIONS
   */
  initiateInterview: async (payload) => {
    const res = await apiClient.post("/api/interview/initiate", payload);
    return res.data;
  },

  getInterviewSession: async (sessionId) => {
    const res = await apiClient.get(`/api/interview/session/${sessionId}`);
    return res.data;
  },

  submitAnswer: async (payload) => {
    const res = await apiClient.post("/api/interview/submit", payload);
    return res.data;
  },

  getNextQuestion: async (payload) => {
    const res = await apiClient.post("/api/interview/next", payload);
    return res.data;
  },

  completeInterview: async (sessionId) => {
    const res = await apiClient.post("/api/interview/complete", { session_id: sessionId });
    return res.data;
  },

  getInterviewReport: async (sessionId) => {
    const res = await apiClient.get(`/api/interview/session/${sessionId}/report`);
    return res.data;
  },

  submitCode: async (payload) => {
    const res = await apiClient.post("/api/coding/submit", payload);
    return res.data;
  },

  getRecordingConfig: async () => {
    const res = await apiClient.get("/api/interview/recording-config");
    return res.data;
  },

  setRecordingConsent: async (sessionId, consent) => {
    const res = await apiClient.post(`/api/interview/session/${sessionId}/recording-consent`, {
      consent: Boolean(consent),
    });
    return res.data;
  },

  uploadInterviewRecording: async (sessionId, videoBlob, consent = true) => {
    const formData = new FormData();
    formData.append("session_id", sessionId);
    formData.append("consent", consent ? "true" : "false");
    formData.append("recording", videoBlob, `recording_${sessionId}.webm`);
    const res = await apiClient.post("/api/interview/upload-recording", formData, {
      headers: { "Content-Type": "multipart/form-data" },
    });
    return res.data;
  },

  fetchInterviewRecordingBlob: async (sessionId) => {
    const res = await apiClient.get(`/api/interview/session/${sessionId}/recording`, {
      responseType: "blob",
    });
    return res.data;
  },

  deleteInterviewRecording: async (sessionId) => {
    const res = await apiClient.delete(`/api/interview/session/${sessionId}/recording`);
    return res.data;
  },

  /**
   * ANALYTICS & DASHBOARD
   */
  getDashboard: async () => {
    const res = await apiClient.get("/api/dashboard/");
    return res.data;
  },

  client: apiClient
};