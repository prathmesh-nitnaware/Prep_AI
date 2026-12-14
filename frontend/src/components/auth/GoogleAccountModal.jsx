import React, { useState } from 'react';
import { X, ShieldCheck } from 'lucide-react';
import { GoogleLogin } from '@react-oauth/google';
import { useAuth } from '../../context/AuthContext';
import './GoogleAccountModal.css';

const GoogleAccountModal = ({ isOpen, onClose, onSuccess }) => {
  const { loginWithGoogle } = useAuth();
  const [error, setError] = useState(null);

  if (!isOpen) return null;

  const hasGoogleClientId = Boolean(
    import.meta.env.VITE_GOOGLE_CLIENT_ID &&
    !import.meta.env.VITE_GOOGLE_CLIENT_ID.startsWith('<')
  );

  const handleCredentialSuccess = async (credentialResponse) => {
    setError(null);
    if (!credentialResponse?.credential) {
      setError('Google Sign-In did not return a valid ID token.');
      return;
    }
    try {
      const result = await loginWithGoogle({
        credential: credentialResponse.credential,
      });

      if (result.success) {
        onClose();
        if (onSuccess) onSuccess(result.user);
      } else {
        setError(result.message || 'Google authentication failed.');
      }
    } catch (err) {
      setError('Connection error during Google account sign-in.');
    }
  };

  return (
    <div className="google-modal-overlay" onClick={onClose}>
      <div className="google-modal-card" onClick={(e) => e.stopPropagation()}>
        <header className="google-modal-header">
          <button onClick={onClose} className="google-modal-close-btn" title="Close">
            <X size={18} />
          </button>

          <h2 className="google-modal-title">Sign in with Google</h2>
          <p className="google-modal-subtitle">
            Authenticate securely with your verified Google account
          </p>
        </header>

        {error && (
          <div style={{
            background: 'var(--danger-subtle)',
            border: '1px solid var(--danger)',
            color: 'var(--danger)',
            padding: '0.6rem 0.85rem',
            borderRadius: '8px',
            fontSize: '0.8rem',
            textAlign: 'center'
          }}>
            {error}
          </div>
        )}

        <div style={{ display: 'flex', justifyContent: 'center', padding: '1rem 0' }}>
          {hasGoogleClientId ? (
            <GoogleLogin
              onSuccess={handleCredentialSuccess}
              onError={() => setError('Google Sign-In was cancelled or failed.')}
              theme="outline"
              size="large"
            />
          ) : (
            <span style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>
              Google Sign-In requires VITE_GOOGLE_CLIENT_ID configuration.
            </span>
          )}
        </div>

        <footer className="google-modal-footer">
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '4px', marginBottom: '4px' }}>
            <ShieldCheck size={14} style={{ color: 'var(--success)' }} />
            <span>Official Google OAuth 2.0 ID Token Verification</span>
          </div>
        </footer>
      </div>
    </div>
  );
};

export default GoogleAccountModal;
