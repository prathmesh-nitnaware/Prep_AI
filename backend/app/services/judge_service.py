"""
app/services/judge_service.py — Self-Hosted Docker Judge0 CE execution adapter.
Submits candidate code using POST /submissions (base64_encoded=false, polling GET /submissions/{token})
against an isolated self-hosted Judge0 CE Docker sandbox. Never executes candidate code inside Flask.
"""
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import requests
from config import Config

logger = logging.getLogger(__name__)

ALLOWED_LANGUAGES = {"python", "javascript", "java", "cpp"}

# Judge0 CE status IDs
STATUS_IN_QUEUE = 1
STATUS_PROCESSING = 2
STATUS_ACCEPTED = 3
STATUS_WRONG_ANSWER = 4
STATUS_TIME_LIMIT_EXCEEDED = 5
STATUS_COMPILATION_ERROR = 6
STATUS_RUNTIME_ERROR_MIN = 7
STATUS_RUNTIME_ERROR_MAX = 12
STATUS_INTERNAL_ERROR = 13
STATUS_EXEC_FORMAT_ERROR = 14

_LANGUAGE_CACHE: Dict[str, Tuple[float, Dict[str, int]]] = {}
_LANGUAGE_CACHE_TTL_SECONDS = 3600.0


class Judge0Error(Exception):
    """Base error for self-hosted Judge0 execution failures."""


class Judge0ConfigError(Judge0Error):
    """Raised when Judge0 API URL configuration is missing or invalid."""


class Judge0RateLimitError(Judge0Error):
    """Raised when Judge0 returns 429 rate limit."""


class Judge0PollTimeoutError(Judge0Error):
    """Raised when Judge0 submission stays queued/processing past poll limit."""


class Judge0UnavailableError(Judge0Error):
    """Raised when Judge0 API is unreachable or fails unexpectedly."""


def clear_language_cache() -> None:
    _LANGUAGE_CACHE.clear()


def normalize_output(text: Optional[str]) -> str:
    """Normalizes line endings and trailing whitespace without discarding content differences."""
    if not text:
        return ""
    unified = str(text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in unified.split("\n")]
    return "\n".join(lines).strip()


def _strict_json_equal(a: Any, e: Any) -> bool:
    if isinstance(a, bool) or isinstance(e, bool):
        return isinstance(a, bool) and isinstance(e, bool) and a == e
    if isinstance(a, (int, float)) and isinstance(e, (int, float)):
        return abs(float(a) - float(e)) <= 1e-6 if (isinstance(a, float) or isinstance(e, float)) else a == e
    if type(a) is not type(e):
        return False
    if isinstance(a, list):
        return len(a) == len(e) and all(_strict_json_equal(x, y) for x, y in zip(a, e))
    if isinstance(a, dict):
        return a.keys() == e.keys() and all(_strict_json_equal(a[k], e[k]) for k in a)
    return a == e


def outputs_match(actual: Optional[str], expected: Optional[str]) -> bool:
    """Compares normalized Judge0 stdout against expected output strictly."""
    norm_actual = normalize_output(actual)
    norm_expected = normalize_output(expected)
    if norm_actual == norm_expected:
        return True
    if not norm_actual or not norm_expected:
        return False
    try:
        parsed_a = json.loads(norm_actual)
        parsed_e = json.loads(norm_expected)
    except (ValueError, TypeError):
        return False
    return _strict_json_equal(parsed_a, parsed_e)


def prepare_executable_source(source_code: str, language: str, challenge: Dict[str, Any]) -> str:
    """
    Appends a safe stdin->function JSON harness ONLY when candidate submitted a challenge function
    without reading stdin directly; standalone stdin/stdout solutions run unmodified.
    """
    fn_name = challenge.get("function_name")
    if not fn_name or not isinstance(source_code, str):
        return source_code

    if language == "python":
        defines_fn = bool(re.search(rf"^\s*def\s+{re.escape(fn_name)}\s*\(", source_code, re.M))
        reads_stdin = ("sys.stdin" in source_code) or ("input(" in source_code) or ('__name__' in source_code)
        if defines_fn and not reads_stdin:
            driver = (
                "\n\n# PrepAI Test Harness\n"
                "import json as _prep_json, sys as _prep_sys\n"
                "if __name__ == '__main__':\n"
                "    _lines = [ln for ln in _prep_sys.stdin.read().splitlines() if ln.strip() != '']\n"
                "    _args = [_prep_json.loads(ln) for ln in _lines]\n"
                f"    _res = {fn_name}(*_args)\n"
                "    print(_prep_json.dumps(_res))\n"
            )
            return source_code + driver

    if language == "javascript":
        defines_fn = bool(
            re.search(rf"\bfunction\s+{re.escape(fn_name)}\s*\(|\b(?:const|let|var)\s+{re.escape(fn_name)}\s*=", source_code)
        )
        reads_stdin = ("readFileSync" in source_code) or ("process.stdin" in source_code) or ("readline" in source_code)
        if defines_fn and not reads_stdin:
            driver = (
                "\n\n// PrepAI Test Harness\n"
                "const _prepFs = require('fs');\n"
                "const _prepLines = _prepFs.readFileSync(0, 'utf8').split(/\\r?\\n/).filter(l => l.trim() !== '');\n"
                "const _prepArgs = _prepLines.map(l => JSON.parse(l));\n"
                f"const _prepRes = {fn_name}(..._prepArgs);\n"
                "console.log(JSON.stringify(_prepRes));\n"
            )
            return source_code + driver

    return source_code


def _match_judge0_language_id(languages_payload: Any, language: str) -> Optional[int]:
    if not isinstance(languages_payload, list):
        return None
    normalized_items = [
        (int(item["id"]), str(item.get("name") or "").lower())
        for item in languages_payload
        if isinstance(item, dict) and item.get("id") is not None and item.get("name")
    ]
    if language == "python":
        for lid, name in normalized_items:
            if "python (3" in name or "python 3" in name:
                return lid
        for lid, name in normalized_items:
            if name.startswith("python") and "(2" not in name and " 2" not in name:
                return lid
    elif language == "javascript":
        for lid, name in normalized_items:
            if "javascript (node" in name or "node.js" in name:
                return lid
        for lid, name in normalized_items:
            if "javascript" in name:
                return lid
    elif language == "java":
        for lid, name in normalized_items:
            if name.startswith("java") and "javascript" not in name:
                return lid
    elif language == "cpp":
        for lid, name in normalized_items:
            if name.startswith("c++") or "c++ (" in name:
                return lid
    return None


class Judge0Service:
    """Self-hosted Docker Judge0 CE client with async polling and bounded retries/timeouts."""

    @staticmethod
    def _headers(cfg: Dict[str, Any]) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        token = str(cfg.get("auth_token") or "").strip()
        if token:
            headers["X-Auth-Token"] = token
        return headers

    @staticmethod
    def _require_config() -> Dict[str, Any]:
        cfg = Config.get_judge0_config()
        api_url = cfg.get("api_url", "")
        if not api_url or not api_url.startswith(("http://", "https://")) or "<" in api_url:
            raise Judge0ConfigError("Judge0 execution service is not configured.")
        auth_token = str(cfg.get("auth_token") or "").strip()
        if auth_token and (auth_token.startswith("<") or "REPLACE_WITH" in auth_token.upper()):
            raise Judge0ConfigError("Judge0 execution service authentication is not configured.")
        return cfg

    def get_language_id(self, language: str) -> int:
        lang = str(language or "").strip().lower()
        if lang not in ALLOWED_LANGUAGES:
            raise ValueError("Unsupported programming language.")

        cfg = self._require_config()
        cache_key = cfg["api_url"]
        cached = _LANGUAGE_CACHE.get(cache_key)
        now = time.monotonic()
        if cached and (now - cached[0]) < _LANGUAGE_CACHE_TTL_SECONDS and lang in cached[1]:
            return cached[1][lang]

        try:
            resp = requests.get(
                f"{cfg['api_url']}/languages",
                headers=self._headers(cfg),
                timeout=cfg["request_timeout"],
            )
        except requests.RequestException as exc:
            logger.warning("Judge0 /languages request failed (%s)", type(exc).__name__)
            raise Judge0UnavailableError("Code execution service is temporarily unavailable.") from exc

        if resp.status_code in (401, 403):
            raise Judge0ConfigError("Execution service authentication failed.")
        if resp.status_code == 429:
            raise Judge0RateLimitError("Execution service rate limit exceeded. Please try again shortly.")
        if resp.status_code >= 400:
            raise Judge0UnavailableError("Code execution service failed to list supported languages.")

        try:
            payload = resp.json()
        except ValueError as exc:
            raise Judge0UnavailableError("Invalid language response from execution service.") from exc

        resolved: Dict[str, int] = {}
        for allowed in ALLOWED_LANGUAGES:
            lid = _match_judge0_language_id(payload, allowed)
            if lid is not None:
                resolved[allowed] = lid

        if lang not in resolved:
            raise Judge0UnavailableError(f"Language '{lang}' is not supported by the execution service.")

        _LANGUAGE_CACHE[cache_key] = (now, resolved)
        return resolved[lang]

    def _resolve_memory_limit_kb(self, cfg: Dict[str, Any], language_id: int, language: Optional[str] = None) -> int:
        # Strict 128 MB RSS limit in cgroup v1 mode and for Python/C++ in RLIMIT_AS mode.
        if not cfg.get("per_process_limits"):
            return 128000

        lang = (language or "").strip().lower()
        if not lang:
            cached = _LANGUAGE_CACHE.get(cfg["api_url"])
            if cached:
                for name, lid in cached[1].items():
                    if lid == int(language_id):
                        lang = name
                        break

        # Under per-process RLIMIT_AS mode (cgroup v2 hosts), Node V8 & OpenJDK reserve
        # large virtual address space (PROT_NONE) before running; worker mem_limit still caps RSS.
        if lang == "javascript":
            return 1024000
        if lang == "java":
            return 5120000
        return 128000

    def submit_submission(
        self,
        source_code: str,
        language_id: int,
        stdin: str = "",
        language: Optional[str] = None,
    ) -> str:
        cfg = self._require_config()
        payload: Dict[str, Any] = {
            "source_code": source_code,
            "language_id": int(language_id),
            "stdin": stdin or "",
            "cpu_time_limit": 2.0,
            "wall_time_limit": 5.0,
            "memory_limit": self._resolve_memory_limit_kb(cfg, language_id, language=language),
            "max_processes_and_or_threads": 30,
            "enable_network": False,
        }
        if cfg.get("per_process_limits"):
            payload["enable_per_process_and_thread_time_limit"] = True
            payload["enable_per_process_and_thread_memory_limit"] = True
        try:
            resp = requests.post(
                f"{cfg['api_url']}/submissions",
                params={"base64_encoded": "false"},
                json=payload,
                headers=self._headers(cfg),
                timeout=cfg["request_timeout"],
            )
        except requests.RequestException as exc:
            logger.warning("Judge0 /submissions POST failed (%s)", type(exc).__name__)
            raise Judge0UnavailableError("Code execution service is temporarily unavailable.") from exc

        if resp.status_code in (401, 403):
            raise Judge0ConfigError("Execution service authentication failed.")
        if resp.status_code == 429:
            raise Judge0RateLimitError("Execution service rate limit exceeded. Please try again shortly.")
        if resp.status_code >= 400:
            raise Judge0UnavailableError("Code execution service rejected the submission.")

        try:
            body = resp.json()
        except ValueError as exc:
            raise Judge0UnavailableError("Malformed submission response from execution service.") from exc

        token = body.get("token") if isinstance(body, dict) else None
        if not token or not isinstance(token, str):
            raise Judge0UnavailableError("Execution service did not return a submission token.")
        return token

    def poll_submission(self, token: str) -> Dict[str, Any]:
        cfg = self._require_config()
        params = {
            "base64_encoded": "false",
            "fields": "stdout,stderr,compile_output,time,memory,status,exit_code,message",
        }

        for attempt in range(cfg["max_poll_attempts"]):
            if attempt > 0:
                time.sleep(cfg["poll_interval"])

            try:
                resp = requests.get(
                    f"{cfg['api_url']}/submissions/{token}",
                    params=params,
                    headers=self._headers(cfg),
                    timeout=cfg["request_timeout"],
                )
            except requests.RequestException as exc:
                logger.warning("Judge0 /submissions poll failed (%s)", type(exc).__name__)
                raise Judge0UnavailableError("Code execution service lost connection while polling.") from exc

            if resp.status_code in (401, 403):
                raise Judge0ConfigError("Execution service authentication failed.")
            if resp.status_code == 429:
                raise Judge0RateLimitError("Execution service rate limit exceeded while polling.")
            if resp.status_code >= 400:
                raise Judge0UnavailableError("Code execution service failed while checking status.")

            try:
                data = resp.json()
            except ValueError as exc:
                raise Judge0UnavailableError("Malformed status response from execution service.") from exc

            status_obj = data.get("status") if isinstance(data, dict) else None
            if not isinstance(status_obj, dict) or status_obj.get("id") is None:
                raise Judge0UnavailableError("Execution status missing from sandbox response.")

            status_id = int(status_obj["id"])
            if status_id in (STATUS_IN_QUEUE, STATUS_PROCESSING):
                continue

            status_desc = str(status_obj.get("description") or "")
            if status_id in (STATUS_INTERNAL_ERROR, STATUS_EXEC_FORMAT_ERROR):
                raise Judge0UnavailableError("Sandbox internal execution error.")

            if status_id == STATUS_ACCEPTED:
                norm_status = "accepted"
            elif status_id == STATUS_WRONG_ANSWER:
                norm_status = "wrong_answer"
            elif status_id == STATUS_TIME_LIMIT_EXCEEDED:
                norm_status = "time_limit_exceeded"
            elif status_id == STATUS_COMPILATION_ERROR:
                norm_status = "compilation_error"
            elif STATUS_RUNTIME_ERROR_MIN <= status_id <= STATUS_RUNTIME_ERROR_MAX:
                norm_status = "runtime_error"
            else:
                norm_status = "failed"

            return {
                "token": token,
                "status_id": status_id,
                "status": norm_status,
                "status_description": status_desc,
                "stdout": data.get("stdout") or "",
                "stderr": data.get("stderr") or "",
                "compile_output": data.get("compile_output") or "",
                "message": data.get("message") or "",
                "time": data.get("time"),
                "memory": data.get("memory"),
            }

        raise Judge0PollTimeoutError("Code execution timed out while waiting for sandbox results.")

    def execute_test_case(
        self,
        source_code: str,
        language_id: int,
        stdin: str = "",
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        token = self.submit_submission(
            source_code=source_code,
            language_id=language_id,
            stdin=stdin,
            language=language,
        )
        return self.poll_submission(token)

    def execute_challenge(self, source_code: str, language: str, challenge: Dict[str, Any]) -> Dict[str, Any]:
        """Executes every verified test case for a challenge independently via Judge0."""
        test_cases = challenge.get("test_cases") or []
        if not test_cases or challenge.get("execution_available") is False:
            raise ValueError("Challenge has no verified executable test cases.")

        lang_id = self.get_language_id(language)
        executable_source = prepare_executable_source(source_code, language, challenge)

        passed_tests = 0
        total_tests = len(test_cases)
        compilation_error = ""
        runtime_error = ""
        timed_out = False
        max_time_s = 0.0
        max_memory_kb = 0
        test_results: List[Dict[str, Any]] = []

        for idx, tc in enumerate(test_cases, start=1):
            is_sample = bool(tc.get("is_sample", False))
            raw_stdin = str(tc.get("input", ""))
            expected_out = str(tc.get("expected_output", ""))

            if compilation_error:
                test_results.append({
                    "case": idx,
                    "hidden": not is_sample,
                    "passed": False,
                    "status": "compilation_error",
                })
                continue

            exec_res = self.execute_test_case(
                source_code=executable_source,
                language_id=lang_id,
                stdin=raw_stdin,
                language=language,
            )

            try:
                if exec_res.get("time") is not None:
                    max_time_s = max(max_time_s, float(exec_res["time"]))
            except (ValueError, TypeError):
                pass
            try:
                if exec_res.get("memory") is not None:
                    max_memory_kb = max(max_memory_kb, int(exec_res["memory"]))
            except (ValueError, TypeError):
                pass

            status = exec_res["status"]
            if status == "compilation_error":
                compilation_error = exec_res["compile_output"] or exec_res["stderr"] or "Compilation error"
                case_passed = False
            elif status == "time_limit_exceeded":
                timed_out = True
                case_passed = False
            elif status == "runtime_error":
                if not runtime_error:
                    runtime_error = exec_res["stderr"] or exec_res["message"] or exec_res["status_description"] or "Runtime error"
                case_passed = False
            elif status in ("accepted", "wrong_answer"):
                case_passed = outputs_match(exec_res["stdout"], expected_out)
                status = "accepted" if case_passed else "wrong_answer"
            else:
                case_passed = False

            if case_passed:
                passed_tests += 1

            case_entry: Dict[str, Any] = {
                "case": idx,
                "hidden": not is_sample,
                "passed": case_passed,
                "status": status,
                "time": exec_res.get("time"),
                "memory": exec_res.get("memory"),
            }
            if is_sample:
                case_entry["input"] = raw_stdin
                case_entry["expected_output"] = expected_out
                case_entry["actual_output"] = normalize_output(exec_res.get("stdout"))
            test_results.append(case_entry)

        all_passed = (
            passed_tests == total_tests
            and total_tests > 0
            and not compilation_error
            and not runtime_error
            and not timed_out
        )

        if compilation_error:
            overall_status = "compilation_error"
        elif timed_out:
            overall_status = "time_limit_exceeded"
        elif runtime_error:
            overall_status = "runtime_error"
        elif all_passed:
            overall_status = "accepted"
        else:
            overall_status = "wrong_answer"

        return {
            "success": all_passed,
            "execution_status": overall_status,
            "passed_tests": passed_tests,
            "total_tests": total_tests,
            "compilation_error": compilation_error or None,
            "runtime_error": runtime_error or None,
            "timed_out": timed_out,
            "execution_time_s": round(max_time_s, 4),
            "memory_kb": max_memory_kb or None,
            "test_results": test_results,
        }


judge0_service = Judge0Service()


class JudgeService:
    """Backward-compatible wrapper around Judge0Service."""

    @classmethod
    def execute(cls, code: str, language: str = "python", stdin: str = "") -> Dict[str, Any]:
        try:
            lang_id = judge0_service.get_language_id(language)
            return judge0_service.execute_test_case(source_code=code, language_id=lang_id, stdin=stdin)
        except Judge0ConfigError:
            return {"error": "Judge0 execution service is not configured"}
        except Judge0Error as exc:
            return {"error": str(exc)}
        except ValueError as exc:
            return {"error": str(exc)}
