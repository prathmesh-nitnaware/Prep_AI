"""
backend/services/ai/schemas.py
==============================
Strict schemas and validation routines for structured AI outputs in PrepAI.
Enforces question-type-aware qualitative validation, STAR analysis,
technical depth levels, and deterministic scoring normalization.
"""
import math
from typing import Any, Dict, List, Optional
from .exceptions import AIValidationError


def _parse_strict_score(val: Any, min_val: int = 0, max_val: int = 100) -> Optional[int]:
    """Parses a finite numeric score while explicitly rejecting booleans and non-numeric values."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        if not math.isfinite(val):
            return None
        return max(min_val, min(max_val, int(round(val))))
    if isinstance(val, str):
        cleaned = val.strip()
        if not cleaned:
            return None
        try:
            parsed = float(cleaned)
        except ValueError:
            return None
        if not math.isfinite(parsed):
            return None
        return max(min_val, min(max_val, int(round(parsed))))
    return None


def clamp_score(val: Any, min_val: int = 0, max_val: int = 10, default: int = 7) -> int:
    """Safely coerces a finite non-boolean numeric value into [min_val, max_val]."""
    if isinstance(val, bool) or val is None:
        return default
    try:
        if isinstance(val, (int, float)):
            if not math.isfinite(val):
                return default
            n = int(round(val))
        elif isinstance(val, str) and val.strip():
            parsed = float(val.strip())
            if not math.isfinite(parsed):
                return default
            n = int(round(parsed))
        else:
            return default
        return max(min_val, min(max_val, n))
    except Exception:
        return default


def ensure_list_of_strings(val: Any, default: List[str] = None) -> List[str]:
    """Ensures input is a clean list of strings."""
    if default is None:
        default = []
    if isinstance(val, list):
        return [str(x).strip() for x in val if x and str(x).strip()]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return default


def validate_questions_output(data: Any, expected_count: int = 5) -> List[Dict[str, Any]]:
    """
    Validates question generation output array.
    Guarantees required fields and clean format.
    """
    if not isinstance(data, list):
        if isinstance(data, dict) and "questions" in data and isinstance(data["questions"], list):
            data = data["questions"]
        else:
            raise AIValidationError("Questions output must be a JSON array.")

    cleaned_questions: List[Dict[str, Any]] = []
    for idx, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            continue

        question_text = str(item.get("question") or item.get("title") or "").strip()
        if not question_text:
            continue

        q_type = str(item.get("question_type") or "technical").lower().strip()
        valid_types = ("technical", "system_design", "coding", "project", "behavioral", "situational", "hr", "mcq")
        if q_type not in valid_types:
            q_type = "technical"

        difficulty = str(item.get("difficulty") or "Medium").capitalize().strip()
        if difficulty not in ("Easy", "Medium", "Hard"):
            difficulty = "Medium"

        intent = str(item.get("intent") or item.get("reason") or "").strip()
        if not intent:
            if idx == 1: intent = "test_fundamentals"
            elif idx == 2: intent = "applied_scenario"
            elif idx == 3: intent = "test_tradeoff_reasoning"
            elif idx == 4: intent = "system_design"
            else: intent = "behavioral"

        cleaned_item: Dict[str, Any] = {
            "id": item.get("id") or idx,
            "question": question_text,
            "topic": str(item.get("topic") or item.get("category") or "General").strip(),
            "difficulty": difficulty,
            "question_type": q_type,
            "intent": intent,
            "expected_concepts": ensure_list_of_strings(item.get("expected_concepts") or item.get("expected_points")),
        }

        # Handle MCQ specific metadata if question_type is MCQ
        if q_type == "mcq":
            options = item.get("options") or []
            if isinstance(options, list) and len(options) >= 2:
                cleaned_item["options"] = [str(o).strip() for o in options]
                cleaned_item["correct_answer"] = str(item.get("correct_answer") or options[0]).strip()

        cleaned_questions.append(cleaned_item)

    if not cleaned_questions:
        raise AIValidationError("No valid questions could be extracted from AI response.")

    return cleaned_questions


def validate_answer_evaluation(data: Any) -> Dict[str, Any]:
    """
    Validates single answer qualitative evaluation output.
    Rejects malformed outputs lacking core qualitative rubric fields instead of fabricating defaults.
    Computes deterministic question-type-adapted content score from qualitative dimensions.
    """
    if not isinstance(data, dict):
        raise AIValidationError("Answer evaluation output must be a JSON object.")

    required_any = ("technical_accuracy", "correctness", "relevance", "reasoning", "clarity", "clarity_score")
    if not any(data.get(k) is not None for k in required_any):
        raise AIValidationError("Answer evaluation missing core qualitative scoring dimensions.")

    if not data.get("feedback") and not data.get("evidence_summary"):
        raise AIValidationError("Answer evaluation missing feedback text.")

    # 1. Qualitative Evaluation Dimensions (0-10)
    relevance = clamp_score(data.get("relevance"), 0, 10, default=5)
    technical_accuracy = clamp_score(
        data.get("technical_accuracy") if data.get("technical_accuracy") is not None else data.get("correctness"),
        0, 10, default=relevance
    )
    depth = clamp_score(
        data.get("depth") if data.get("depth") is not None else data.get("technical_depth"),
        0, 10, default=technical_accuracy
    )
    completeness = clamp_score(data.get("completeness"), 0, 10, default=depth)
    reasoning = clamp_score(
        data.get("reasoning") if data.get("reasoning") is not None else data.get("clarity_score"),
        0, 10, default=technical_accuracy
    )
    clarity = clamp_score(
        data.get("clarity") if data.get("clarity") is not None else data.get("clarity_score"),
        0, 10, default=reasoning
    )
    evidence = clamp_score(data.get("evidence"), 0, 10, default=depth)

    # 2. Technical Depth Level (1 to 5)
    depth_level_raw = data.get("technical_depth_level") or data.get("depth_level")
    depth_level = clamp_score(depth_level_raw, 1, 5, default=3)

    # 3. Technical Errors List
    technical_errors = ensure_list_of_strings(data.get("technical_errors") or data.get("errors"))

    # 4. STAR Analysis (for behavioral / situational questions)
    star_raw = data.get("star_analysis") or {}
    if not isinstance(star_raw, dict):
        star_raw = {}
    
    star_situation = bool(star_raw.get("situation", False))
    star_task = bool(star_raw.get("task", False))
    star_action = bool(star_raw.get("action", False))
    star_result = bool(star_raw.get("result", False))
    star_elements_present = sum([star_situation, star_task, star_action, star_result])
    star_score = int(round((star_elements_present / 4.0) * 100))

    star_analysis = {
        "situation": star_situation,
        "task": star_task,
        "action": star_action,
        "result": star_result,
        "star_score": star_score,
    }

    # 5. Deterministic Content Score Computation
    q_type = str(data.get("question_type") or "technical").lower().strip()
    if q_type in ("behavioral", "situational", "hr"):
        weighted_points = (
            relevance * 0.15 +
            reasoning * 0.25 +
            clarity * 0.20 +
            (star_score / 10.0) * 0.40
        )
    elif q_type in ("system_design", "project"):
        weighted_points = (
            technical_accuracy * 0.30 +
            depth * 0.25 +
            reasoning * 0.20 +
            completeness * 0.15 +
            relevance * 0.10
        )
    else:  # standard technical / coding
        weighted_points = (
            technical_accuracy * 0.35 +
            depth * 0.25 +
            completeness * 0.15 +
            reasoning * 0.15 +
            relevance * 0.10
        )

    # Subtract minor deterministic penalty if factual technical errors are confirmed
    error_penalty = min(2.0, len(technical_errors) * 0.5)
    final_score_10 = max(1.0, min(10.0, weighted_points - error_penalty))
    final_score_100 = int(round(final_score_10 * 10))

    feedback = str(data.get("feedback") or data.get("evidence_summary") or "").strip()
    if not feedback:
        raise AIValidationError("Answer evaluation feedback cannot be empty.")
    strengths = ensure_list_of_strings(data.get("strengths"), default=[])
    improvements = ensure_list_of_strings(
        data.get("improvements") or data.get("weaknesses") or data.get("improvement"),
        default=[]
    )

    # 6. Action Recommendation & Validated Skills
    rec_action = str(data.get("recommended_next_action") or data.get("action") or "continue").lower().strip()
    valid_actions = ("probe_deeper", "increase_difficulty", "decrease_difficulty", "change_topic", "behavioral", "continue")
    if rec_action not in valid_actions:
        rec_action = "continue"

    missing_concepts = ensure_list_of_strings(data.get("missing_concepts") or data.get("missing_points"))
    technical_errors = ensure_list_of_strings(data.get("technical_errors") or data.get("errors"))
    tradeoffs_identified = ensure_list_of_strings(data.get("tradeoffs_identified") or data.get("trade_offs"))
    tradeoffs_missed = ensure_list_of_strings(data.get("tradeoffs_missed") or data.get("missed_tradeoffs"))
    validated_skills = ensure_list_of_strings(data.get("validated_skills") or data.get("skills_demonstrated"))
    recommended_follow_up = str(data.get("recommended_follow_up") or "").strip()
    evidence_summary = str(data.get("evidence_summary") or feedback).strip()

    return {
        "score": final_score_100,
        "score_10": int(round(final_score_10)),
        "relevance": relevance,
        "technical_accuracy": technical_accuracy,
        "correctness": technical_accuracy,
        "depth": depth,
        "technical_depth": depth,
        "completeness": completeness,
        "reasoning": reasoning,
        "clarity_score": clarity,
        "confidence_score": 8,  # System metadata confidence
        "evidence": evidence,
        "evidence_summary": evidence_summary,
        "technical_depth_level": depth_level,
        "technical_errors": technical_errors,
        "missing_concepts": missing_concepts,
        "tradeoffs_identified": tradeoffs_identified,
        "tradeoffs_missed": tradeoffs_missed,
        "validated_skills": validated_skills,
        "star_analysis": star_analysis,
        "recommended_next_action": rec_action,
        "recommended_follow_up": recommended_follow_up,
        "feedback": feedback,
        "strengths": strengths,
        "improvements": improvements,
    }


def validate_adaptive_question(data: Any) -> Dict[str, Any]:
    """
    Validates a single dynamic, adaptive interview question output.
    """
    if isinstance(data, list) and len(data) > 0:
        data = data[0]
    if not isinstance(data, dict):
        raise AIValidationError("Adaptive question output must be a JSON object.")

    question_text = str(data.get("question") or data.get("title") or "").strip()
    if not question_text:
        raise AIValidationError("Adaptive question missing question text.")

    q_type = str(data.get("question_type") or "technical").lower().strip()
    valid_types = ("technical", "system_design", "coding", "project", "behavioral", "situational", "hr")
    if q_type not in valid_types:
        q_type = "technical"

    difficulty_raw = data.get("difficulty")
    if isinstance(difficulty_raw, int):
        difficulty = clamp_score(difficulty_raw, 1, 5, default=3)
    elif str(difficulty_raw).isdigit():
        difficulty = clamp_score(int(difficulty_raw), 1, 5, default=3)
    else:
        difficulty = 3

    intent = str(data.get("intent") or data.get("reason") or "adaptive_inquiry").strip()

    return {
        "id": data.get("id") or 1,
        "question": question_text,
        "topic": str(data.get("topic") or "Adaptive Competency").strip(),
        "skill": str(data.get("skill") or "Technical Reasoning").strip(),
        "difficulty": difficulty,
        "question_type": q_type,
        "intent": intent,
        "expected_concepts": ensure_list_of_strings(data.get("expected_concepts")),
        "evaluation_criteria": ensure_list_of_strings(data.get("evaluation_criteria")),
        "follow_up_allowed": bool(data.get("follow_up_allowed", True)),
        "stage": str(data.get("stage") or "adaptive").strip(),
    }


def validate_final_report(data: Any) -> Dict[str, Any]:
    """
    Validates narrative final report output.
    Numeric metrics are calculated by backend; AI provides narrative interpretation.
    """
    if not isinstance(data, dict):
        raise AIValidationError("Final report output must be a JSON object.")

    summary = str(data.get("summary") or data.get("overview") or "").strip()
    if not summary:
        raise AIValidationError("Final report missing executive summary.")

    key_strengths = ensure_list_of_strings(data.get("key_strengths") or data.get("strengths"), default=[])
    growth_areas = ensure_list_of_strings(data.get("growth_areas") or data.get("improvements") or data.get("weaknesses"), default=[])
    validated_skills = ensure_list_of_strings(data.get("validated_skills") or data.get("skills_validated"), default=[])
    skills_requiring_validation = ensure_list_of_strings(data.get("skills_requiring_validation") or data.get("skills_to_improve"), default=[])
    technical_topics = ensure_list_of_strings(data.get("technical_topics_to_revise") or data.get("topics_to_review"), default=[])
    comm_recommendations = ensure_list_of_strings(data.get("communication_recommendations") or data.get("recommendations"), default=[])
    readiness = str(data.get("interview_readiness_level") or "").strip()
    hiring_recommendation = str(data.get("hiring_recommendation") or data.get("verdict") or "").strip()

    return {
        "summary": summary,
        "key_strengths": key_strengths,
        "growth_areas": growth_areas,
        "validated_skills": validated_skills,
        "skills_requiring_validation": skills_requiring_validation,
        "technical_topics_to_revise": technical_topics,
        "communication_recommendations": comm_recommendations,
        "interview_readiness_level": readiness,
        "hiring_recommendation": hiring_recommendation,
    }


VALID_CODING_CORRECTNESS_STATUSES = ("likely_correct", "partially_correct", "incorrect", "uncertain")


def validate_coding_evaluation(data: Any) -> Dict[str, Any]:
    """Validates static AI DSA code analysis strictly without fabricating execution results."""
    if not isinstance(data, dict) or not data:
        raise AIValidationError("Coding evaluation must be a non-empty JSON object.")

    raw_status = data.get("correctness_status")
    if raw_status is not None:
        if not isinstance(raw_status, str) or raw_status.strip().lower() not in VALID_CODING_CORRECTNESS_STATUSES:
            raise AIValidationError(
                "Coding evaluation 'correctness_status' must be likely_correct, partially_correct, incorrect, or uncertain."
            )
        correctness_status = raw_status.strip().lower()
    else:
        raw_success = data.get("success")
        if not isinstance(raw_success, bool):
            raise AIValidationError("Coding evaluation missing valid 'correctness_status' or boolean 'success' field.")
        correctness_status = "likely_correct" if raw_success else "incorrect"

    if "success" in data and not isinstance(data.get("success"), bool):
        raise AIValidationError("Coding evaluation 'success' must be a boolean when provided.")

    raw_clarity = data["clarity_score"] if "clarity_score" in data else data.get("clarity")
    clarity = _parse_strict_score(raw_clarity, 0, 10)
    if clarity is None:
        raise AIValidationError("Coding evaluation missing valid numeric clarity_score (0-10).")

    raw_confidence = data["confidence_score"] if "confidence_score" in data else data.get("confidence")
    confidence = _parse_strict_score(raw_confidence, 0, 10)
    if confidence is None:
        raise AIValidationError("Coding evaluation missing valid numeric confidence_score (0-10).")

    raw_logical = data.get("logical_correctness") if data.get("logical_correctness") is not None else data.get("feedback")
    if not isinstance(raw_logical, str) or not raw_logical.strip():
        raise AIValidationError("Coding evaluation missing non-empty logical_correctness assessment.")
    logical_correctness = raw_logical.strip()

    raw_feedback = data.get("feedback") if data.get("feedback") is not None else logical_correctness
    if not isinstance(raw_feedback, str) or not raw_feedback.strip():
        raise AIValidationError("Coding evaluation missing non-empty feedback.")
    feedback = raw_feedback.strip()

    for req_str_key in ("time_complexity", "space_complexity", "code_quality"):
        val = data.get(req_str_key)
        if not isinstance(val, str) or not val.strip():
            raise AIValidationError(f"Coding evaluation missing non-empty '{req_str_key}'.")

    time_complexity = str(data["time_complexity"]).strip()
    space_complexity = str(data["space_complexity"]).strip()
    code_quality = str(data["code_quality"]).strip()

    for list_key in ("potential_bugs", "edge_cases", "suggestions", "improvements"):
        val = data.get(list_key)
        if val is not None and not isinstance(val, (list, str)):
            raise AIValidationError(f"Coding evaluation '{list_key}' must be a list or string.")

    potential_bugs = ensure_list_of_strings(data.get("potential_bugs"))
    edge_cases = ensure_list_of_strings(data.get("edge_cases"))
    raw_suggestions = data.get("suggestions") if data.get("suggestions") is not None else data.get("improvements")
    suggestions = ensure_list_of_strings(raw_suggestions)

    raw_corrected = data.get("corrected_approach")
    if raw_corrected is not None and not isinstance(raw_corrected, str):
        raise AIValidationError("Coding evaluation 'corrected_approach' must be a string.")
    corrected_approach = str(raw_corrected or "").strip()

    raw_uncertainty = data.get("uncertainty_note")
    if raw_uncertainty is not None and not isinstance(raw_uncertainty, str):
        raise AIValidationError("Coding evaluation 'uncertainty_note' must be a string.")
    uncertainty_note = str(raw_uncertainty or "").strip()

    is_uncertain = (
        correctness_status == "uncertain"
        or confidence <= 5
        or bool(uncertainty_note)
    )
    if is_uncertain and not uncertainty_note:
        uncertainty_note = "Static analysis confidence is limited; edge cases or runtime semantics could not be verified without execution."

    return {
        "correctness_status": correctness_status,
        "logical_correctness": logical_correctness,
        "potential_bugs": potential_bugs,
        "edge_cases": edge_cases,
        "time_complexity": time_complexity,
        "space_complexity": space_complexity,
        "code_quality": code_quality,
        "clarity_score": clarity,
        "confidence_score": confidence,
        "is_uncertain": is_uncertain,
        "uncertainty_note": uncertainty_note,
        "feedback": feedback,
        "suggestions": suggestions,
        "corrected_approach": corrected_approach,
    }


def validate_resume_analysis(data: Any) -> Dict[str, Any]:
    """Validates resume scoring and extraction output without fabricating scores or defaults."""
    if not isinstance(data, dict) or not data:
        raise AIValidationError("Resume analysis must be a non-empty JSON object.")

    raw_score = data.get("score") if data.get("score") is not None else data.get("ats_score")
    ats_score = _parse_strict_score(raw_score, 0, 100)
    if ats_score is None:
        raise AIValidationError("Resume analysis missing a valid numeric ATS score.")

    raw_summary = data.get("summary")
    if not isinstance(raw_summary, str) or not raw_summary.strip():
        raise AIValidationError("Resume analysis missing non-empty summary.")
    summary = raw_summary.strip()

    for list_field in (
        "extracted_skills",
        "skills",
        "strengths",
        "improvements",
        "missing_keywords",
        "missing_skills",
        "items_to_delete",
        "parts_to_delete",
        "deletions",
        "interview_focus_areas",
    ):
        val = data.get(list_field)
        if val is not None and not isinstance(val, (list, str)):
            raise AIValidationError(f"Resume analysis field '{list_field}' must be a list or string.")

    extracted_skills = ensure_list_of_strings(data.get("extracted_skills") if data.get("extracted_skills") is not None else data.get("skills"))
    strengths = ensure_list_of_strings(data.get("strengths"))
    improvements = ensure_list_of_strings(data.get("improvements"))
    missing_keywords = ensure_list_of_strings(data.get("missing_keywords") if data.get("missing_keywords") is not None else data.get("missing_skills"))

    raw_cat_scores = data.get("category_scores")
    if raw_cat_scores is not None and not isinstance(raw_cat_scores, dict):
        raise AIValidationError("Resume analysis 'category_scores' must be a JSON object.")

    category_scores: Dict[str, Optional[int]] = {}
    for key in (
        "technical_skills_match",
        "experience_relevance",
        "quantified_impact",
        "formatting_ats_parseability",
    ):
        if isinstance(raw_cat_scores, dict) and key in raw_cat_scores and raw_cat_scores[key] is not None:
            parsed_sub = _parse_strict_score(raw_cat_scores[key], 0, 100)
            if parsed_sub is None:
                raise AIValidationError(f"Resume analysis invalid score in category_scores.{key}.")
            category_scores[key] = parsed_sub
        else:
            category_scores[key] = None

    bullet_improvements = []
    raw_bullets = data.get("bullet_improvements")
    if raw_bullets is not None and not isinstance(raw_bullets, list):
        raise AIValidationError("Resume analysis 'bullet_improvements' must be a list.")
    if isinstance(raw_bullets, list):
        for b in raw_bullets:
            if isinstance(b, dict) and b.get("original") and b.get("optimized"):
                bullet_improvements.append({
                    "original": str(b["original"]).strip(),
                    "optimized": str(b["optimized"]).strip()
                })

    interview_focus_areas = ensure_list_of_strings(data.get("interview_focus_areas"))
    items_to_delete = ensure_list_of_strings(
        data.get("items_to_delete")
        if data.get("items_to_delete") is not None
        else (data.get("parts_to_delete") if data.get("parts_to_delete") is not None else data.get("deletions"))
    )

    return {
        "score": ats_score,
        "ats_score": ats_score,
        "summary": summary,
        "category_scores": category_scores,
        "extracted_skills": extracted_skills,
        "skills": extracted_skills,
        "strengths": strengths,
        "improvements": improvements,
        "items_to_delete": items_to_delete,
        "missing_keywords": missing_keywords,
        "missing_skills": missing_keywords,
        "bullet_improvements": bullet_improvements,
        "interview_focus_areas": interview_focus_areas,
    }

