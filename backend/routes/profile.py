"""
routes/profile.py — Profile & Resume routes using Neon PostgreSQL
"""
import base64
import tempfile
import os
from datetime import datetime, timezone
from flask import Blueprint, request, jsonify
from utils.auth_helpers import token_required
from models.user_model import get_user_by_id, update_user_fields, clear_resume_fields
from utils.resume_parser import extract_text_from_file

profile_bp = Blueprint("profile", __name__)


from werkzeug.utils import secure_filename
from utils.middleware import rate_limit, invalidate_user_cache

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB


@profile_bp.route("/resume/upload", methods=["POST"])
@token_required
@rate_limit
def upload_resume(current_user):
    try:
        if "resume" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        file = request.files.get("resume")
        if not file or not file.filename:
            return jsonify({"error": "Empty filename"}), 400

        safe_name = secure_filename(file.filename)
        _, ext = os.path.splitext(safe_name.lower())
        if not safe_name or ext not in ALLOWED_EXTENSIONS:
            return jsonify({"error": "Invalid file type. Only PDF, DOCX, and TXT files are allowed."}), 400

        file_bytes = file.read(MAX_FILE_SIZE + 1)
        if not file_bytes:
            return jsonify({"error": "Uploaded file is empty."}), 400
        if len(file_bytes) > MAX_FILE_SIZE:
            return jsonify({"error": "File size exceeds the 10MB limit."}), 400

        # Validate binary container headers
        if ext == ".pdf" and not file_bytes.startswith(b"%PDF-"):
            return jsonify({"error": "Invalid PDF file structure."}), 400
        if ext == ".docx" and not file_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            return jsonify({"error": "Invalid DOCX file structure."}), 400

        encoded_string = base64.b64encode(file_bytes).decode("utf-8")

        # Extract text for AI context safely using NamedTemporaryFile
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(file_bytes)

        try:
            extracted_text = extract_text_from_file(tmp_path)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

        if not isinstance(extracted_text, str) or not extracted_text.strip():
            return jsonify({"error": "Could not extract readable text from uploaded resume."}), 400

        user_id = str(current_user["id"])
        update_user_fields(user_id, {
            "resume_data":       encoded_string,
            "resume_filename":   safe_name,
            "resume_text":       extracted_text,
            "resume_updated_at": datetime.now(timezone.utc),
        })
        invalidate_user_cache(user_id)

        return jsonify({"success": True, "filename": safe_name, "extracted_text": extracted_text[:500]}), 200

    except Exception as e:
        return jsonify({"error": "Failed to process resume"}), 500


@profile_bp.route("/resume/get", methods=["GET"])
@token_required
def get_resume(current_user):
    user = get_user_by_id(str(current_user["id"]))
    if not user:
        return jsonify({"error": "User not found"}), 404

    has_resume = bool(user.get("resume_data"))
    return jsonify({
        "has_resume":      has_resume,
        "resume_filename": user.get("resume_filename") if has_resume else None,
        "resume_data":     user.get("resume_data") if has_resume else None,
        "resume_text":     user.get("resume_text", "") if has_resume else "",
    }), 200


@profile_bp.route("/resume/delete", methods=["DELETE"])
@token_required
def delete_resume(current_user):
    try:
        user_id = str(current_user["id"])
        clear_resume_fields(user_id)
        invalidate_user_cache(user_id)
        return jsonify({"success": True, "message": "Resume deleted successfully"}), 200
    except Exception:
        return jsonify({"error": "Failed to delete resume"}), 500


@profile_bp.route("/update", methods=["PUT"])
@token_required
def update_profile(current_user):
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data:
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        allowed = [
            "name", "bio", "github", "linkedin", "website",
            "education", "current_job", "target_job", "onboarding_completed"
        ]
        update_doc = {k: data[k] for k in allowed if k in data}

        user_id = str(current_user["id"])
        if update_doc:
            update_user_fields(user_id, update_doc)
            invalidate_user_cache(user_id)

        return jsonify({"message": "Profile updated successfully"}), 200

    except Exception:
        return jsonify({"error": "Failed to update profile"}), 500