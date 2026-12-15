"""
routes/coding.py — Coding Dojo routes using Neon PostgreSQL, Self-Hosted Docker Judge0 Sandbox & Gemini Review
=================================================================================================================
"""
import logging
from flask import Blueprint, request, jsonify
from utils.auth_helpers import token_required
from utils.middleware import rate_limit
from extensions import get_db, dict_cursor
from .coding_data import CHALLENGES
from app.services.judge_service import (
    judge0_service,
    Judge0ConfigError,
    Judge0PollTimeoutError,
    Judge0RateLimitError,
    Judge0UnavailableError,
)
from services.ai import (
    AIServiceError,
    AIValidationError,
    gemini_service,
    build_coding_evaluation_prompt,
    validate_coding_evaluation,
    record_ai_usage,
)

logger = logging.getLogger(__name__)
coding_bp = Blueprint("coding", __name__)

ALLOWED_CODING_LANGUAGES = {"python", "javascript", "java", "cpp"}
ALLOWED_CODING_ACTIONS = {"run", "submit"}
MAX_CODE_SIZE_CHARS = 50000


def _serialize_challenge_public(challenge: dict) -> dict:
    """Returns challenge metadata without exposing hidden test cases or expected outputs."""
    test_cases = challenge.get("test_cases") or []
    execution_available = bool(challenge.get("execution_available") and test_cases)
    payload = {
        "id": challenge["id"],
        "title": challenge["title"],
        "difficulty": challenge["difficulty"],
        "description": challenge["description"],
        "constraints": challenge.get("constraints", []),
        "starter_code": challenge.get("starter_code", ""),
        "sample_input": challenge.get("sample_input", ""),
        "sample_output": challenge.get("sample_output", ""),
        "execution_available": execution_available,
        "test_case_count": len(test_cases),
    }
    if challenge.get("function_name"):
        payload["function_name"] = challenge["function_name"]
    return payload


@coding_bp.route("/challenges", methods=["GET"])
@token_required
def get_challenges(current_user):
    """Returns the list for the Dojo selection screen without leaking hidden test cases."""
    return jsonify([_serialize_challenge_public(c) for c in CHALLENGES]), 200


@coding_bp.route("/challenge/<challenge_id>", methods=["GET"])
@token_required
def get_single_challenge(current_user, challenge_id):
    """Returns a specific challenge by ID without leaking hidden test cases."""
    challenge = next((c for c in CHALLENGES if c["id"] == challenge_id), None)
    if not challenge:
        return jsonify({"error": "Challenge not found"}), 404
    return jsonify(_serialize_challenge_public(challenge)), 200


@coding_bp.route("/submit", methods=["POST"])
@token_required
@rate_limit
def submit_challenge(current_user):
    """Executes candidate code via hosted Judge0 against verified test cases, attaches advisory AI review, and saves submit attempts to Neon."""
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        challenge_id = data.get("challenge_id")
        if not isinstance(challenge_id, str) or not challenge_id.strip():
            return jsonify({"error": "challenge_id is required"}), 400
        challenge_id = challenge_id.strip()

        raw_code = data.get("code")
        if not isinstance(raw_code, str) or not raw_code.strip():
            return jsonify({"error": "Code is required and cannot be blank."}), 400
        if len(raw_code) > MAX_CODE_SIZE_CHARS:
            return jsonify({"error": "Code must not exceed 50KB."}), 400

        language = str(data.get("language", "python")).strip().lower()
        if language not in ALLOWED_CODING_LANGUAGES:
            return jsonify({"error": "Unsupported programming language."}), 400

        action = str(data.get("action", "submit")).strip().lower()
        if action not in ALLOWED_CODING_ACTIONS:
            return jsonify({"error": "Invalid action. Expected 'run' or 'submit'."}), 400

        challenge = next((c for c in CHALLENGES if c["id"] == challenge_id), None)
        if not challenge:
            return jsonify({"error": "Challenge not found"}), 404

        if not challenge.get("execution_available") or not challenge.get("test_cases"):
            return jsonify({
                "error": "Automated test cases are not yet verified for this challenge.",
                "execution_unavailable": True,
            }), 400

        # Execute candidate code strictly in hosted Judge0 sandboxes (never inside Flask)
        try:
            exec_res = judge0_service.execute_challenge(
                source_code=raw_code,
                language=language,
                challenge=challenge,
            )
        except ValueError as val_err:
            return jsonify({"error": str(val_err)}), 400
        except Judge0ConfigError as cfg_err:
            logger.warning("Judge0 configuration error (%s) challenge=%s", type(cfg_err).__name__, challenge_id)
            return jsonify({
                "error": "Code execution sandbox is not configured.",
                "sandbox_unavailable": True,
            }), 503
        except Judge0RateLimitError as rl_err:
            logger.warning("Judge0 rate limit (%s) challenge=%s", type(rl_err).__name__, challenge_id)
            return jsonify({
                "error": "Code execution service rate limit exceeded. Please try again shortly.",
                "rate_limited": True,
            }), 429
        except Judge0PollTimeoutError as to_err:
            logger.warning("Judge0 polling timeout (%s) challenge=%s", type(to_err).__name__, challenge_id)
            return jsonify({
                "error": "Code execution timed out waiting for sandbox results. Please try again.",
                "execution_timeout": True,
            }), 504
        except Judge0UnavailableError as unavail_err:
            logger.warning("Judge0 unavailable (%s) challenge=%s", type(unavail_err).__name__, challenge_id)
            return jsonify({
                "error": "Code execution sandbox is temporarily unavailable.",
                "sandbox_unavailable": True,
            }), 503

        # Execution truth comes exclusively from Judge0 test outcomes, never from AI review
        execution_passed = bool(exec_res["success"])

        # Advisory AI feedback (optional commentary on clarity/complexity; cannot award pass credit)
        user_id = str(current_user["id"])
        clarity_score = None
        confidence_score = None
        suggestions = []
        ai_feedback = "Judge0 test execution completed. Advisory AI code review is temporarily unavailable."
        ai_feedback_available = False

        prompt = build_coding_evaluation_prompt(
            challenge_title=challenge["title"],
            challenge_desc=challenge["description"],
            code=raw_code,
            language=language,
        )
        try:
            ai_res = gemini_service.execute_structured_request(
                prompt=prompt,
                request_type="CODING_EVALUATION",
                validator=validate_coding_evaluation,
            )
            ai_data = ai_res.data
            record_ai_usage("CODING_EVALUATION", result=ai_res, user_id=user_id)
            clarity_score = ai_data["clarity_score"]
            confidence_score = ai_data["confidence_score"]
            suggestions = ai_data.get("suggestions", [])
            ai_feedback = ai_data["feedback"]
            ai_feedback_available = True
        except AIValidationError as val_err:
            logger.warning("Coding AI review validation failed (%s) challenge=%s", type(val_err).__name__, challenge_id)
            record_ai_usage(
                "CODING_EVALUATION",
                user_id=user_id,
                status="unavailable",
                model="none",
                validation_failed=True,
            )
        except AIServiceError as ai_err:
            logger.warning("Coding AI review unavailable (%s) challenge=%s", type(ai_err).__name__, challenge_id)
            record_ai_usage(
                "CODING_EVALUATION",
                user_id=user_id,
                status="unavailable",
                model="none",
            )

        result = {
            "success": execution_passed,
            "execution_status": exec_res["execution_status"],
            "passed_tests": exec_res["passed_tests"],
            "total_tests": exec_res["total_tests"],
            "compilation_error": exec_res["compilation_error"],
            "runtime_error": exec_res["runtime_error"],
            "timed_out": exec_res["timed_out"],
            "execution_time_s": exec_res["execution_time_s"],
            "memory_kb": exec_res["memory_kb"],
            "test_results": exec_res["test_results"],
            "ai_feedback_available": ai_feedback_available,
            "clarity_score": clarity_score,
            "confidence_score": confidence_score,
            "feedback": ai_feedback,
            "suggestions": suggestions,
        }

        if action == "submit":
            with get_db() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO coding_submissions
                            (user_id, challenge_id, code, success, clarity_score, confidence_score, feedback)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            user_id,
                            challenge_id,
                            raw_code,
                            execution_passed,
                            clarity_score,
                            confidence_score,
                            ai_feedback,
                        )
                    )

        return jsonify(result), 200

    except Exception as e:
        logger.error("Coding submit error: %s", type(e).__name__)
        return jsonify({"error": "Failed to evaluate code"}), 500


@coding_bp.route("/leaderboard", methods=["GET"])
@token_required
def get_leaderboard(current_user):
    """Top 20 users by number of unique challenges solved."""
    try:
        with get_db() as conn:
            with dict_cursor(conn) as cur:
                cur.execute(
                    """
                    SELECT
                        u.name,
                        COUNT(DISTINCT cs.challenge_id) AS challenges_solved,
                        COUNT(DISTINCT cs.challenge_id) * 500 AS score
                    FROM coding_submissions cs
                    JOIN users u ON cs.user_id = u.id
                    WHERE cs.success = TRUE
                    GROUP BY u.id, u.name
                    ORDER BY score DESC
                    LIMIT 20
                    """
                )
                rows = cur.fetchall()

        return jsonify([dict(r) for r in rows]), 200

    except Exception as e:
        logger.error("Leaderboard error: %s", type(e).__name__)
        return jsonify({"error": "Failed to load leaderboard"}), 500