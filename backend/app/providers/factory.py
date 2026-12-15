"""
Deprecated compatibility factory — delegates to central services.ai.gemini_service.
"""
from services.ai import gemini_service


class AIFactory:
    _instance = None

    @classmethod
    def get_provider(cls):
        if cls._instance is None:
            cls._instance = gemini_service
        return cls._instance


ai_service = AIFactory.get_provider()
