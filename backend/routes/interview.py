"""
routes/interview.py — Interview routes using Neon PostgreSQL & Interview Orchestrator
====================================================================================
Hybrid AI + Deterministic Business Logic Architecture:
- Single-call structured question generation
- Isolated single-answer subjective evaluation
- Deterministic objective/MCQ verification & mathematical scoring
- Single-call narrative report generation with persistent caching
- Idempotency & duplicate submission protection
- Consent-gated, owner-scoped WebM recording storage with retention cleanup
"""
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename
from config import Config
from utils.auth_helpers import token_required
from utils.middleware import rate_limit, cache_response, invalidate_user_cache
from extensions import get_db, dict_cursor
from services.ai.exceptions import AIServiceError
from services.ai.orchestrator import orchestrator, calculate_interview_scores
from models.user_model import get_user_by_id

logger = logging.getLogger(__name__)
interview_bp = Blueprint("interview", __name__)

MAX_RECORDING_SIZE = 50 * 1024 * 1024  # 50 MB
WEBM_MAGIC_HEADER = b"\x1a\x45\xdf\xa3"
ALLOWED_RECORDING_MIMES = {"video/webm", "audio/webm", "application/octet-stream", ""}
RECORDING_RETENTION_DAYS = max(1, int(os.getenv("RECORDING_RETENTION_DAYS", "30")))
CLEANUP_INTERVAL_SECONDS = max(60, int(os.getenv("RECORDING_CLEANUP_INTERVAL_SECONDS", "3600")))
_LAST_CLEANUP_AT = 0.0
_RECORDING_FILENAME_RE = re.compile(
    r"^recording_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.webm$",
    re.IGNORECASE,
)


def _recordings_dir() -> str:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, "storage", "recordings")


def _canonical_uuid(val: str, label: str = "id") -> str:
    try:
        return str(uuid.UUID(str(val)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid {label}") from exc


def _resolve_safe_path(base_dir: str, filename: str) -> str:
    """Resolves filename inside base_dir and prevents any directory or symlink traversal."""
    real_base = os.path.realpath(base_dir)
    real_target = os.path.realpath(os.path.join(real_base, filename))
    if os.path.commonpath([real_base, real_target]) != real_base or real_target == real_base:
        raise ValueError("Unsafe recording path")
    return real_target


def _recording_filepath(user_id: str, session_id: str) -> str:
    clean_uid = _canonical_uuid(user_id, "user_id")
    clean_sid = _canonical_uuid(session_id, "session_id")
    return _resolve_safe_path(_recordings_dir(), f"recording_{clean_uid}_{clean_sid}.webm")


def _clear_recording_url_db(user_id: str, session_id: str) -> None:
    try:
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE interviews SET recording_url = '' WHERE id = %s AND user_id = %s",
                    (session_id, user_id),
                )
    except Exception:
        pass


def _cleanup_expired_recordings(retention_days: int | None = None) -> int:
    """Physically deletes expired recording files older than retention_days. Returns deleted count."""
    global _LAST_CLEANUP_AT
    _LAST_CLEANUP_AT = time.monotonic()
    effective_days = RECORDING_RETENTION_DAYS if retention_days is None else max(1, int(retention_days))
    rec_dir = _recordings_dir()
    if not os.path.isdir(rec_dir):
        return 0
    real_rec_dir = os.path.realpath(rec_dir)
    cutoff = datetime.now(timezone.utc) - timedelta(days=effective_days)
    deleted_count = 0
    try:
        for fname in os.listdir(rec_dir):
            raw_path = os.path.join(real_rec_dir, fname)
            if os.path.islink(raw_path):
                continue
            try:
                fpath = _resolve_safe_path(real_rec_dir, fname)
            except ValueError:
                continue
            if not os.path.isfile(fpath):
                continue
            mtime = datetime.fromtimestamp(os.path.getmtime(fpath), tz=timezone.utc)
            if mtime < cutoff:
                try:
                    os.remove(fpath)
                    deleted_count += 1
                    match = _RECORDING_FILENAME_RE.match(fname)
                    if match:
                        _clear_recording_url_db(match.group(1), match.group(2))
                except OSError:
                    pass
    except OSError:
        pass
    return deleted_count


def _maybe_cleanup_expired_recordings() -> None:
    """Opportunistic throttled retention cleanup for in-process Flask workers without external schedulers."""
    if (time.monotonic() - _LAST_CLEANUP_AT) >= CLEANUP_INTERVAL_SECONDS:
        _cleanup_expired_recordings()


def _delete_session_recording_files(user_id: str, session_id: str) -> None:
    """Removes any recording file associated with a user's interview session."""
    clean_uid = _canonical_uuid(user_id, "user_id")
    clean_sid = _canonical_uuid(session_id, "session_id")
    legacy_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "uploads",
        "recordings",
    )
    candidates = [_recording_filepath(clean_uid, clean_sid)]
    if os.path.isdir(legacy_dir):
        candidates.append(_resolve_safe_path(legacy_dir, f"recording_{clean_sid}.webm"))
    for path in candidates:
        if os.path.isfile(path) and not os.path.islink(path):
            try:
                os.remove(path)
            except OSError:
                pass


def _is_valid_uuid(val: str) -> bool:
    try:
        uuid.UUID(str(val))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _row_to_dict(row: dict) -> dict:
    """Serialize a DB row — converts UUID → str, datetime → ISO string."""
    if not row:
        return {}
    result = {}
    for k, v in row.items():
        if hasattr(v, "hex"):           # UUID
            result[k] = str(v)
        elif hasattr(v, "isoformat"):   # datetime
            result[k] = v.isoformat()
        else:
            result[k] = v
    return result


# ── GET RESUME CONTEXT ──────────────────────────────────────
@interview_bp.route("/resume-context", methods=["GET"])
@token_required
def get_resume_context(current_user):
    user = get_user_by_id(str(current_user["id"]))
    if user and user.get("resume_text"):
        return jsonify({
            "has_resume": True,
            "resume_text": user["resume_text"],
            "resume_filename": user.get("resume_filename")
        }), 200
    return jsonify({
        "has_resume": False,
        "resume_text": "",
        "resume_filename": None
    }), 200


# ── INITIATE SESSION ────────────────────────────────────────
@interview_bp.route("/initiate", methods=["POST"])
@token_required
@rate_limit
def initiate_session(current_user):
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        role = str(data.get("role", "Software Engineer"))[:100]
        experience = str(data.get("experience", "Mid-Level"))[:50]
        focus = str(data.get("focus", "General"))[:100]
        difficulty = str(data.get("difficulty", "Medium"))[:50]
        resume_ctx = str(data.get("resume_context", ""))[:2000]
        job_description = str(data.get("job_description", data.get("jd", "")))[:4000]

        try:
            raw_count = int(data.get("question_count", data.get("intensity", 5)))
        except (ValueError, TypeError):
            return jsonify({"error": "question_count must be an integer"}), 400
        question_count = min(15, max(3, raw_count))

        session, questions = orchestrator.initiate_interview(
            user_id=str(current_user["id"]),
            role=role,
            experience=experience,
            focus=focus,
            difficulty=difficulty,
            resume_ctx=resume_ctx,
            question_count=question_count,
            job_description=job_description,
        )

        first_q = questions[0] if questions else {}

        return jsonify({
            "session": session,
            "session_id": session.get("id"),
            "question": first_q,
            "first_question": first_q,
            "recordings_enabled": Config.is_recordings_enabled(),
        }), 200

    except AIServiceError as ae:
        return jsonify({"error": str(ae), "ai_unavailable": True}), 503
    except Exception as e:
        logger.error("Initiate session error: %s", type(e).__name__)
        return jsonify({"error": "Failed to initiate interview session"}), 500


# ── SUBMIT ANSWER ───────────────────────────────────────────
@interview_bp.route("/submit", methods=["POST"])
@token_required
@rate_limit
def submit_answer(current_user):
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        session_id = data.get("session_id")
        raw_question = data.get("question", {})
        question_id = data.get("question_id")
        skipped = bool(data.get("skipped", False))
        answer = str(data.get("answer", "")).strip()[:5000]
        user_id = str(current_user["id"])

        if not session_id:
            return jsonify({"error": "session_id is required"}), 400
        if not _is_valid_uuid(session_id):
            return jsonify({"error": "Session not found"}), 404

        if not skipped and not answer:
            return jsonify({"error": "Answer cannot be empty unless skipped"}), 400

        raw_signals = data.get("signals")
        if isinstance(raw_signals, dict) and ("voice" in raw_signals or "camera" in raw_signals):
            signals = {
                "voice": raw_signals.get("voice") if isinstance(raw_signals.get("voice"), dict) else {},
                "camera": raw_signals.get("camera") if isinstance(raw_signals.get("camera"), dict) else {},
            }
        else:
            voice_m = data.get("voice_metrics") if isinstance(data.get("voice_metrics"), dict) else {}
            camera_m = data.get("camera_metrics") if isinstance(data.get("camera_metrics"), dict) else {}
            signals = {"voice": voice_m, "camera": camera_m} if (voice_m or camera_m) else {}

        if isinstance(raw_question, str):
            question_dict = {"id": question_id or 1, "question": raw_question, "title": raw_question}
        elif isinstance(raw_question, dict):
            question_dict = dict(raw_question)
            if "id" not in question_dict and question_id is not None:
                question_dict["id"] = question_id
        else:
            question_dict = {"id": question_id or 1, "question": str(raw_question)}

        feedback = orchestrator.evaluate_and_submit_answer(
            session_id=session_id,
            user_id=user_id,
            question_data=question_dict,
            answer_text=answer,
            signals=signals,
            skipped=skipped,
        )

        return jsonify({"feedback": feedback}), 200

    except ValueError as ve:
        return jsonify({"error": str(ve)}), 404
    except AIServiceError as ae:
        return jsonify({"error": str(ae), "ai_unavailable": True, "evaluation_status": "unavailable"}), 503
    except Exception as e:
        logger.error("Submit answer error: %s", type(e).__name__)
        return jsonify({"error": "Failed to submit answer"}), 500


# ── NEXT QUESTION (Adaptive & Strategy-Aware) ───────────────
@interview_bp.route("/next", methods=["POST"])
@token_required
@rate_limit
def next_question(current_user):
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        session_id = data.get("session_id")
        try:
            current_index = int(data.get("current_index", data.get("current_question_index", 0)))
        except (ValueError, TypeError):
            return jsonify({"error": "current_index must be an integer"}), 400
        user_id = str(current_user["id"])

        if not session_id:
            return jsonify({"error": "session_id is required"}), 400
        if not _is_valid_uuid(session_id):
            return jsonify({"error": "Session not found"}), 404

        result = orchestrator.get_or_generate_next_question(
            session_id=session_id,
            user_id=user_id,
            current_index=current_index,
        )

        return jsonify(result), 200

    except ValueError as ve:
        return jsonify({"error": str(ve)}), 404
    except AIServiceError as ae:
        return jsonify({"error": str(ae), "ai_unavailable": True}), 503
    except Exception as e:
        logger.error("Next question error: %s", type(e).__name__)
        return jsonify({"error": "Failed to fetch next question"}), 500


# ── COMPLETE SESSION & GENERATE REPORT ──────────────────────
@interview_bp.route("/complete", methods=["POST"])
@token_required
@rate_limit
def complete_session(current_user):
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        session_id = data.get("session_id")
        user_id = str(current_user["id"])

        if not session_id:
            return jsonify({"error": "session_id is required"}), 400
        if not _is_valid_uuid(session_id):
            return jsonify({"error": "Session not found"}), 404

        report = orchestrator.get_or_generate_final_report(
            session_id=session_id,
            user_id=user_id,
        )

        invalidate_user_cache(user_id)
        return jsonify({"success": True, "report": report}), 200

    except ValueError as ve:
        return jsonify({"error": str(ve)}), 404
    except AIServiceError as ae:
        return jsonify({"error": str(ae), "ai_unavailable": True, "evaluation_status": "unavailable"}), 503
    except Exception as e:
        logger.error("Complete session error: %s", type(e).__name__)
        return jsonify({"error": "Failed to generate interview report"}), 500


# ── GET FINAL REPORT ─────────────────────────────────────────
@interview_bp.route("/report/<session_id>", methods=["GET"])
@interview_bp.route("/session/<session_id>/report", methods=["GET"])
@token_required
def get_final_report(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Session not found"}), 404
    try:
        user_id = str(current_user["id"])
        report = orchestrator.get_or_generate_final_report(
            session_id=session_id,
            user_id=user_id,
        )
        return jsonify({"report": report, "success": True}), 200
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 404
    except AIServiceError as ae:
        return jsonify({"error": str(ae), "ai_unavailable": True, "evaluation_status": "unavailable"}), 503
    except Exception as e:
        logger.error("Get final report error: %s", type(e).__name__)
        return jsonify({"error": "Failed to fetch report"}), 500


# ── GET INTERVIEW AI TELEMETRY (Phase 4) ──────────────────────
@interview_bp.route("/session/<session_id>/telemetry", methods=["GET"])
@token_required
def get_session_telemetry(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Interview session not found or access denied"}), 404
    try:
        user_id = str(current_user["id"])
        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    "SELECT id FROM interviews WHERE id = %s AND user_id = %s",
                    (session_id, user_id)
                )
                if not cur.fetchone():
                    return jsonify({"error": "Interview session not found or access denied"}), 404

        from services.ai.orchestrator import get_interview_ai_summary
        summary = get_interview_ai_summary(session_id)
        return jsonify(summary), 200
    except Exception as e:
        logger.error("Get session telemetry error: %s", type(e).__name__)
        return jsonify({"error": "Failed to fetch interview telemetry"}), 500


# ── HISTORY ─────────────────────────────────────────────────
@interview_bp.route("/history", methods=["GET"])
@token_required
@cache_response(ttl=45)
def get_history(current_user):
    try:
        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    """
                    SELECT id, role, experience, difficulty, status, overall_score, category_scores, created_at
                    FROM interviews
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    """,
                    (str(current_user["id"]),)
                )
                rows = cur.fetchall()

        history = [_row_to_dict(r) for r in rows]
        return jsonify(history), 200

    except Exception as e:
        logger.error("Get history error: %s", type(e).__name__)
        return jsonify({"error": "Failed to load interview history"}), 500


# ── DELETE SESSION ───────────────────────────────────────────
@interview_bp.route("/delete/<session_id>", methods=["DELETE"])
@token_required
def delete_session(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Session not found"}), 404
    try:
        user_id = str(current_user["id"])
        with get_db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM interviews WHERE id = %s AND user_id = %s",
                    (session_id, user_id)
                )
                if cur.rowcount == 0:
                    return jsonify({"error": "Session not found"}), 404

        _delete_session_recording_files(user_id, session_id)
        invalidate_user_cache(user_id)
        return jsonify({"success": True}), 200

    except Exception as e:
        logger.error("Delete session error: %s", type(e).__name__)
        return jsonify({"error": "Failed to delete interview session"}), 500


# ── GET SESSION ──────────────────────────────────────────────
@interview_bp.route("/session/<session_id>", methods=["GET"])
@token_required
def get_session(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Session not found"}), 404
    try:
        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    "SELECT * FROM interviews WHERE id = %s AND user_id = %s",
                    (session_id, str(current_user["id"]))
                )
                row = cur.fetchone()

        if not row:
            return jsonify({"error": "Session not found"}), 404

        _maybe_cleanup_expired_recordings()
        session = _row_to_dict(row)
        for json_col in ("questions", "answers", "report", "interview_state", "strategy"):
            if isinstance(session.get(json_col), str):
                session[json_col] = json.loads(session[json_col])

        user_id = str(current_user["id"])
        rec_available = False
        if session.get("recording_url"):
            try:
                rec_path = _recording_filepath(user_id, session_id)
                if os.path.isfile(rec_path):
                    cutoff = datetime.now(timezone.utc) - timedelta(days=RECORDING_RETENTION_DAYS)
                    mtime = datetime.fromtimestamp(os.path.getmtime(rec_path), tz=timezone.utc)
                    if mtime < cutoff:
                        _delete_session_recording_files(user_id, session_id)
                        _clear_recording_url_db(user_id, session_id)
                    else:
                        rec_available = True
                else:
                    _clear_recording_url_db(user_id, session_id)
            except ValueError:
                rec_available = False

        session["recording_available"] = rec_available
        session["recordings_enabled"] = Config.is_recordings_enabled()
        session.pop("recording_url", None)
        return jsonify(session), 200

    except Exception as e:
        logger.error("Get session error: %s", type(e).__name__)
        return jsonify({"error": "Failed to load interview session"}), 500


# ── RECORDING CONFIG & CONSENT ───────────────────────────────
@interview_bp.route("/recording-config", methods=["GET"])
@token_required
def get_recording_config(current_user):
    return jsonify({
        "recordings_enabled": Config.is_recordings_enabled(),
        "retention_days": RECORDING_RETENTION_DAYS,
    }), 200


@interview_bp.route("/session/<session_id>/recording-consent", methods=["POST"])
@token_required
def set_recording_consent(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Session not found"}), 404
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict) or not isinstance(data.get("consent"), bool):
            return jsonify({"error": "consent boolean is required"}), 400
        consent = data["consent"]
        if consent and not Config.is_recordings_enabled():
            return jsonify({
                "error": "Server-side interview recording is disabled in this deployment.",
                "recordings_enabled": False,
            }), 403
        user_id = str(current_user["id"])

        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    "SELECT interview_state FROM interviews WHERE id = %s AND user_id = %s FOR UPDATE",
                    (session_id, user_id),
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"error": "Session not found"}), 404
                state = row.get("interview_state") or {}
                if isinstance(state, str):
                    state = json.loads(state)
                state["recording_consent"] = consent
                state["recording_consent_at"] = datetime.now(timezone.utc).isoformat()
                cur.execute(
                    "UPDATE interviews SET interview_state = %s WHERE id = %s AND user_id = %s",
                    (json.dumps(state), session_id, user_id),
                )

        return jsonify({"success": True, "recording_consent": consent}), 200
    except Exception as e:
        logger.error("Recording consent error: %s", type(e).__name__)
        return jsonify({"error": "Failed to update recording consent"}), 500


# ── UPLOAD SESSION RECORDING (Consent-Gated & Validated) ────
@interview_bp.route("/upload-recording", methods=["POST"])
@token_required
@rate_limit
def upload_recording(current_user):
    if not Config.is_recordings_enabled():
        return jsonify({
            "error": "Server-side interview recording storage is disabled in this deployment.",
            "recordings_enabled": False,
        }), 403
    try:
        session_id = request.form.get("session_id")
        if not session_id:
            return jsonify({"error": "session_id is required"}), 400
        if not _is_valid_uuid(session_id):
            return jsonify({"error": "Session not found"}), 404

        if request.content_length and request.content_length > MAX_RECORDING_SIZE + 1024 * 1024:
            return jsonify({"error": "Recording exceeds the 50MB size limit."}), 413

        if "recording" not in request.files:
            return jsonify({"error": "No recording file uploaded"}), 400

        file = request.files["recording"]
        raw_filename = (file.filename or "").strip() if file else ""
        if not file or not raw_filename:
            return jsonify({"error": "Empty recording file"}), 400
        if "\x00" in raw_filename or "/" in raw_filename or "\\" in raw_filename or ".." in raw_filename:
            return jsonify({"error": "Invalid recording filename."}), 400

        safe_name = secure_filename(raw_filename)
        _, ext = os.path.splitext(safe_name.lower())
        if not safe_name or ext != ".webm":
            return jsonify({"error": "Invalid file type. Only .webm recordings are accepted."}), 400

        mime_type = (file.mimetype or "").split(";")[0].strip().lower()
        if mime_type not in ALLOWED_RECORDING_MIMES:
            return jsonify({"error": "Invalid MIME type for recording."}), 400

        file_bytes = file.read(MAX_RECORDING_SIZE + 1)
        if not file_bytes:
            return jsonify({"error": "Empty recording payload"}), 400
        if len(file_bytes) > MAX_RECORDING_SIZE:
            return jsonify({"error": "Recording exceeds the 50MB size limit."}), 413
        if not file_bytes.startswith(WEBM_MAGIC_HEADER):
            return jsonify({"error": "Invalid WebM container header."}), 400

        form_consent = request.form.get("consent", "").strip().lower() in ("true", "1", "yes")
        user_id = str(current_user["id"])

        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    "SELECT id, interview_state FROM interviews WHERE id = %s AND user_id = %s FOR UPDATE",
                    (session_id, user_id)
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"error": "Interview session not found or unauthorized"}), 404

                state = row.get("interview_state") or {}
                if isinstance(state, str):
                    state = json.loads(state)

                if not (form_consent or state.get("recording_consent") is True):
                    return jsonify({"error": "Explicit recording consent is required before uploading."}), 400

                state["recording_consent"] = True
                state["recording_uploaded_at"] = datetime.now(timezone.utc).isoformat()
                state["recording_retention_days"] = RECORDING_RETENTION_DAYS

                rec_dir = _recordings_dir()
                os.makedirs(rec_dir, exist_ok=True)
                file_path = _recording_filepath(user_id, session_id)
                with open(file_path, "wb") as out_f:
                    out_f.write(file_bytes)

                auth_api_url = f"/api/interview/session/{session_id}/recording"
                cur.execute(
                    "UPDATE interviews SET recording_url = %s, interview_state = %s WHERE id = %s AND user_id = %s",
                    (auth_api_url, json.dumps(state), session_id, user_id)
                )

        _cleanup_expired_recordings()
        return jsonify({
            "success": True,
            "recording_url": auth_api_url,
            "retention_days": RECORDING_RETENTION_DAYS,
        }), 200

    except Exception as e:
        logger.error("Upload recording error: %s", type(e).__name__)
        return jsonify({"error": "Failed to upload session recording"}), 500


# ── RETRIEVE / DELETE SESSION RECORDING (Owner-Only) ────────
@interview_bp.route("/session/<session_id>/recording", methods=["GET"])
@token_required
def get_recording(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Session not found"}), 404
    try:
        user_id = str(current_user["id"])
        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    "SELECT recording_url FROM interviews WHERE id = %s AND user_id = %s",
                    (session_id, user_id),
                )
                row = cur.fetchone()
                if not row or not row.get("recording_url"):
                    return jsonify({"error": "Recording not found"}), 404

        file_path = _recording_filepath(user_id, session_id)
        if not os.path.isfile(file_path):
            _clear_recording_url_db(user_id, session_id)
            return jsonify({"error": "Recording not found"}), 404

        cutoff = datetime.now(timezone.utc) - timedelta(days=RECORDING_RETENTION_DAYS)
        mtime = datetime.fromtimestamp(os.path.getmtime(file_path), tz=timezone.utc)
        if mtime < cutoff:
            _delete_session_recording_files(user_id, session_id)
            _clear_recording_url_db(user_id, session_id)
            return jsonify({"error": "Recording expired under retention policy"}), 404

        resp = send_file(file_path, mimetype="video/webm", as_attachment=False)
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    except Exception as e:
        logger.error("Get recording error: %s", type(e).__name__)
        return jsonify({"error": "Failed to retrieve recording"}), 500


@interview_bp.route("/session/<session_id>/recording", methods=["DELETE"])
@token_required
def delete_recording(current_user, session_id):
    if not _is_valid_uuid(session_id):
        return jsonify({"error": "Session not found"}), 404
    try:
        user_id = str(current_user["id"])
        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    "SELECT id, interview_state FROM interviews WHERE id = %s AND user_id = %s FOR UPDATE",
                    (session_id, user_id),
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"error": "Session not found"}), 404
                state = row.get("interview_state") or {}
                if isinstance(state, str):
                    state = json.loads(state)
                state["recording_consent"] = False
                cur.execute(
                    "UPDATE interviews SET recording_url = '', interview_state = %s WHERE id = %s AND user_id = %s",
                    (json.dumps(state), session_id, user_id),
                )

        _delete_session_recording_files(user_id, session_id)
        return jsonify({"success": True}), 200
    except Exception as e:
        logger.error("Delete recording error: %s", type(e).__name__)
        return jsonify({"error": "Failed to delete recording"}), 500
