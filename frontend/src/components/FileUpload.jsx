import React, { useState, useRef } from 'react';
import { UploadCloud, FileText, X, AlertCircle } from 'lucide-react';
import "./components.css"; // Uses the globally upgraded glass & glow styles

const FileUpload = ({ onFileSelect, accept = ".pdf,.docx,.txt", label = "Upload Resume" }) => {
  const [dragActive, setDragActive] = useState(false);
  const [selectedFile, setSelectedFile] = useState(null);
  const [error, setError] = useState(null);
  const inputRef = useRef(null);

  // Handle Drag Events
  const handleDrag = (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.type === "dragenter" || e.type === "dragover") {
      setDragActive(true);
    } else if (e.type === "dragleave") {
      setDragActive(false);
    }
  };

  // Handle Drop Event
  const handleDrop = (e) => {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      validateAndSetFile(e.dataTransfer.files[0]);
    }
  };

  // Handle Manual Click Selection
  const handleChange = (e) => {
    e.preventDefault();
    if (e.target.files && e.target.files[0]) {
      validateAndSetFile(e.target.files[0]);
    }
  };

  // Validation & State Update
  const validateAndSetFile = (file) => {
    // Check file type
    const fileExtension = file.name.split('.').pop().toLowerCase();
    const allowedExtensions = accept.replace(/\./g, '').split(',');
    
    if (!allowedExtensions.includes(fileExtension)) {
      setError(`Invalid file type. Please upload ${accept}`);
      return;
    }

    // Check file size (Max 10MB, aligned with backend limit)
    if (file.size > 10 * 1024 * 1024) {
      setError("File is too large (Max 10MB)");
      return;
    }

    setError(null);
    setSelectedFile(file);
    if (onFileSelect) onFileSelect(file);
  };

  // Remove File
  const clearFile = () => {
    setSelectedFile(null);
    if (inputRef.current) inputRef.current.value = "";
    if (onFileSelect) onFileSelect(null);
  };

  return (
    <div className="file-upload-wrapper">
      <div 
        className={`upload-dropzone ${dragActive ? 'drag-active' : ''} ${error ? 'border-error' : ''}`}
        onDragEnter={handleDrag}
        onDragLeave={handleDrag}
        onDragOver={handleDrag}
        onDrop={handleDrop}
        onClick={() => inputRef.current.click()}
      >
        <input 
          ref={inputRef}
          type="file" 
          className="hidden-input" 
          accept={accept} 
          onChange={handleChange}
        />

        {!selectedFile ? (
          <div className="upload-prompt">
            <div className="icon-glow-circle">
              <UploadCloud size={32} />
            </div>
            <span className="upload-subtext">{label}</span>
            <span className="file-types">Drag & drop or click to browse ({accept})</span>
          </div>
        ) : (
          <div className="file-preview-card" onClick={(e) => e.stopPropagation()}>
            <div className="file-info">
              <div className="file-icon">
                <FileText size={24} />
              </div>
              <div className="file-details">
                <span className="file-name">{selectedFile.name}</span>
                <span className="file-size">{(selectedFile.size / 1024 / 1024).toFixed(2)} MB</span>
              </div>
            </div>
            <button className="remove-btn" onClick={clearFile} title="Remove file">
              <X size={18} />
            </button>
          </div>
        )}
      </div>

      {error && (
        <div className="error-message fade-in">
          <AlertCircle size={16} />
          <span>{error}</span>
        </div>
      )}
    </div>
  );
};

export default FileUpload;
