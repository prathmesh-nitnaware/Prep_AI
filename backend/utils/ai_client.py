"""
Deprecated Ollama helper wrapper — configured from Config with explicit timeout and no fake fallbacks.
"""
import json
import ollama
from config import Config
from services.ai.exceptions import AIServiceError

MODEL_NAME = Config.OLLAMA_MODEL


def generate_question(role, experience, focus, resume):
    prompt = f"""
    You are a professional technical interviewer.
    Role: {role}
    Experience Level: {experience}
    Focus Area: {focus}
    Candidate Resume Context: {str(resume or '')[:500]}

    Return ONLY a valid JSON object.
    Structure:
    {{
    "title": "Question Title",
    "description": "The actual interview question text",
    "input_format": "text or code",
    "output_format": "text or code"
    }}
    """
    client = ollama.Client(host=Config.OLLAMA_HOST, timeout=30.0)
    try:
        response = client.chat(
            model=MODEL_NAME,
            messages=[{"role": "user", "content": prompt}],
            options={"temperature": 0.2},
        )
        content = response["message"]["content"]
        start = content.find("{")
        end = content.rfind("}")
        if start == -1 or end == -1 or end < start:
            raise AIServiceError("Invalid JSON object returned by Ollama.")
        return json.loads(content[start:end + 1])
    except AIServiceError:
        raise
    except Exception as e:
        raise AIServiceError(f"Ollama question generation unavailable ({type(e).__name__})") from e


class AIClient:
    def __init__(self):
        self.model = MODEL_NAME
        self.client = ollama.Client(host=Config.OLLAMA_HOST, timeout=30.0)

    def chat(self, messages):
        return self.client.chat(model=self.model, messages=messages)


client = AIClient()