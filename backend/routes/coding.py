"""
routes/coding.py — Coding Dojo routes using Neon PostgreSQL & Gemini Static DSA Code Analysis
==============================================================================================
"""
import logging
from flask import Blueprint, request, jsonify
from utils.auth_helpers import token_required
from utils.middleware import rate_limit
from extensions import get_db, dict_cursor
from .coding_data import CHALLENGES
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
ALLOWED_CODING_ACTIONS = {"analyze", "run", "submit"}
MAX_CODE_SIZE_CHARS = 50000


def _serialize_challenge_public(challenge: dict) -> dict:
    """Returns challenge metadata for AI code analysis without exposing hidden test cases."""
    payload = {
        "id": challenge["id"],
        "title": challenge["title"],
        "difficulty": challenge["difficulty"],
        "description": challenge["description"],
        "constraints": challenge.get("constraints", []),
        "starter_code": challenge.get("starter_code", ""),
        "sample_input": challenge.get("sample_input", ""),
        "sample_output": challenge.get("sample_output", ""),
        "analysis_available": True,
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
    """Performs AI-powered static DSA code analysis via Gemini; never executes code or awards unverified leaderboard points."""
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
            return jsonify({"error": "Invalid action. Expected 'analyze', 'run', or 'submit'."}), 400

        challenge = next((c for c in CHALLENGES if c["id"] == challenge_id), None)
        if not challenge:
            return jsonify({"error": "Challenge not found"}), 404

        user_id = str(current_user["id"])
        prompt = build_coding_evaluation_prompt(
            challenge_title=challenge["title"],
            challenge_desc=challenge["description"],
            code=raw_code,
            language=language,
            constraints=challenge.get("constraints", []),
            sample_input=challenge.get("sample_input", ""),
            sample_output=challenge.get("sample_output", ""),
        )
        try:
            ai_res = gemini_service.execute_structured_request(
                prompt=prompt,
                request_type="CODING_EVALUATION",
                validator=validate_coding_evaluation,
            )
            ai_data = ai_res.data
            record_ai_usage("CODING_EVALUATION", result=ai_res, user_id=user_id)
        except AIValidationError as val_err:
            logger.warning("Coding AI analysis validation failed (%s) challenge=%s", type(val_err).__name__, challenge_id)
            record_ai_usage(
                "CODING_EVALUATION",
                user_id=user_id,
                status="unavailable",
                model="none",
                validation_failed=True,
            )
            return jsonify({
                "error": "AI code analysis returned an invalid response. Please try again shortly.",
                "ai_unavailable": True,
            }), 503
        except AIServiceError as ai_err:
            logger.warning("Coding AI analysis unavailable (%s) challenge=%s", type(ai_err).__name__, challenge_id)
            record_ai_usage(
                "CODING_EVALUATION",
                user_id=user_id,
                status="unavailable",
                model="none",
            )
            return jsonify({
                "error": "AI code analysis is temporarily unavailable. Please try again shortly.",
                "ai_unavailable": True,
            }), 503

        result = {
            "analysis_mode": "ai_static_analysis",
            "analysis_completed": True,
            "execution_performed": False,
            "leaderboard_awarded": False,
            # Explicitly false: static AI reasoning never replaces test execution
            "success": False,
            "disclaimer": "Static AI DSA code analysis only. Code was not executed or verified against runtime test cases.",
            "correctness_status": ai_data["correctness_status"],
            "logical_correctness": ai_data["logical_correctness"],
            "potential_bugs": ai_data["potential_bugs"],
            "edge_cases": ai_data["edge_cases"],
            "time_complexity": ai_data["time_complexity"],
            "space_complexity": ai_data["space_complexity"],
            "code_quality": ai_data["code_quality"],
            "clarity_score": ai_data["clarity_score"],
            "confidence_score": ai_data["confidence_score"],
            "is_uncertain": ai_data["is_uncertain"],
            "uncertainty_note": ai_data["uncertainty_note"],
            "ai_feedback_available": True,
            "feedback": ai_data["feedback"],
            "suggestions": ai_data["suggestions"],
            "corrected_approach": ai_data["corrected_approach"],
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
                            # Never mark AI-reviewed code as execution-verified solved
                            False,
                            ai_data["clarity_score"],
                            ai_data["confidence_score"],
                            ai_data["feedback"],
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