"""
Legacy / unused Judge0 external execution adapter.
Not wired to active routes. Kept isolated for potential future sandbox integration.
Requires JUDGE0_API_KEY in environment variables; contains no hardcoded secrets.
"""
import base64
import os
import requests


class JudgeService:
    """
    Legacy optional adapter for submitting code to Judge0.
    """
    DEFAULT_JUDGE0_URL = "https://judge0-ce.p.rapidapi.com"

    LANGUAGE_IDS = {
        "python": 71,
        "javascript": 63,
        "java": 62,
        "cpp": 54,
    }

    @classmethod
    def execute(cls, code: str, language: str = "python", stdin: str = ""):
        api_key = os.getenv("JUDGE0_API_KEY", "").strip()
        if not api_key:
            return {"error": "Judge0 execution service is not configured"}

        judge0_url = os.getenv("JUDGE0_URL", cls.DEFAULT_JUDGE0_URL).rstrip("/")
        payload = {
            "source_code": base64.b64encode(code.encode("utf-8")).decode("utf-8"),
            "language_id": cls.LANGUAGE_IDS.get(language, 71),
            "stdin": base64.b64encode(stdin.encode("utf-8")).decode("utf-8"),
        }

        headers = {
            "content-type": "application/json",
            "X-RapidAPI-Key": api_key,
            "X-RapidAPI-Host": os.getenv("JUDGE0_RAPIDAPI_HOST", "judge0-ce.p.rapidapi.com"),
        }

        response = requests.post(
            f"{judge0_url}/submissions?base64_encoded=true&wait=true",
            json=payload,
            headers=headers,
            timeout=15,
        )

        if response.status_code == 201:
            result = response.json()
            return {
                "stdout": base64.b64decode(result.get("stdout", "")).decode("utf-8") if result.get("stdout") else "",
                "stderr": base64.b64decode(result.get("stderr", "")).decode("utf-8") if result.get("stderr") else "",
                "compile_output": base64.b64decode(result.get("compile_output", "")).decode("utf-8") if result.get("compile_output") else "",
                "time": result.get("time"),
                "memory": result.get("memory"),
                "status": result.get("status", {}).get("description"),
            }

        return {"error": "Submission failed"}
