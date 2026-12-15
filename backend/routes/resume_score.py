"""
routes/resume_score.py — Resume scoring using Neon PostgreSQL & Central Gemini Service
======================================================================================
"""
import os
import logging
import tempfile
from flask import Blueprint, request, jsonify
from werkzeug.utils import secure_filename
from utils.auth_helpers import token_required
from utils.middleware import rate_limit
from utils.resume_parser import extract_text_from_file
from extensions import get_db
from services.ats_matcher import analyze_resume_vs_jd
from services.ai import (
    AIServiceError,
    AIValidationError,
    gemini_service,
    build_resume_analysis_prompt,
    validate_resume_analysis,
    record_ai_usage,
)

resume_bp = Blueprint("resume", __name__)
logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB


@resume_bp.route("/score", methods=["POST"])
@token_required
@rate_limit
def score_resume(current_user):
    try:
        if "resume" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        file = request.files["resume"]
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

        if ext == ".pdf" and not file_bytes.startswith(b"%PDF-"):
            return jsonify({"error": "Invalid PDF file structure."}), 400
        if ext == ".docx" and not file_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            return jsonify({"error": "Invalid DOCX file structure."}), 400

        raw_jd = str(request.form.get("job_description") or request.form.get("jd") or "").strip()
        target_role = str(request.form.get("role") or request.form.get("target_role") or "Software Engineer")[:100]
        job_description = raw_jd[:4000]

        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(file_bytes)

        try:
            resume_text = extract_text_from_file(tmp_path)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

        if not isinstance(resume_text, str) or not resume_text.strip():
            return jsonify({"error": "Could not extract readable text from uploaded resume."}), 400

        deterministic_match = analyze_resume_vs_jd(
            resume_text=resume_text,
            job_description=job_description,
            target_role=target_role,
        )

        prompt = build_resume_analysis_prompt(
            resume_text=resume_text,
            target_role=target_role,
            job_description=job_description
        )

        user_id = str(current_user["id"])
        try:
            ai_res = gemini_service.execute_structured_request(
                prompt=prompt,
                request_type="RESUME_SCORING",
                validator=validate_resume_analysis,
            )
            result_data = ai_res.data
            record_ai_usage("RESUME_SCORING", result=ai_res, user_id=user_id)
        except AIValidationError as val_err:
            logger.warning("Resume AI analysis validation failed (%s)", type(val_err).__name__)
            record_ai_usage(
                "RESUME_SCORING",
                user_id=user_id,
                status="unavailable",
                model="none",
                validation_failed=True,
            )
            return jsonify({
                "error": "AI resume evaluation is temporarily unavailable.",
                "ai_unavailable": True,
            }), 503
        except AIServiceError as ai_err:
            logger.warning("Resume AI analysis unavailable (%s)", type(ai_err).__name__)
            record_ai_usage(
                "RESUME_SCORING",
                user_id=user_id,
                status="unavailable",
                model="none",
            )
            return jsonify({
                "error": "AI resume evaluation is temporarily unavailable.",
                "ai_unavailable": True,
            }), 503

        result_data["deterministic_match"] = deterministic_match
        result_data["evaluation_source"] = "ai"
        result_data["score_breakdown_meta"] = {
            "ats_score_source": "ai_evaluation",
            "keyword_match_source": deterministic_match["method"],
        }

        # Save history to Neon
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO resumes (user_id, role, score, summary)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        target_role,
                        result_data["score"],
                        result_data["summary"],
                    )
                )

        return jsonify(result_data), 200

    except Exception as e:
        logger.error("Resume scoring error: %s", type(e).__name__)
        return jsonify({"error": "Failed to analyze resume"}), 500