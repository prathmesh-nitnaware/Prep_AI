"""
services/ats_matcher.py — Deterministic resume-to-job-description keyword matching.
Extracts verified technical keywords from resumes and job descriptions using strict
boundary matching without AI calls or fabricated scores/skills.
"""
import re
from typing import Any, Dict, List, Tuple

# Ordered (canonical_display_name, list_of_lowercase_aliases)
CANONICAL_SKILLS: List[Tuple[str, Tuple[str, ...]]] = [
    ("Python", ("python",)),
    ("Java", ("java",)),
    ("JavaScript", ("javascript", "ecmascript")),
    ("TypeScript", ("typescript",)),
    ("C++", ("c++", "cpp")),
    ("C#", ("c#", "csharp")),
    ("Go", ("go", "golang")),
    ("Rust", ("rust",)),
    ("SQL", ("sql",)),
    ("NoSQL", ("nosql",)),
    ("HTML", ("html", "html5")),
    ("CSS", ("css", "css3")),
    ("React", ("react", "reactjs", "react.js")),
    ("Next.js", ("next.js", "nextjs")),
    ("Node.js", ("node.js", "nodejs")),
    ("Express", ("express", "expressjs", "express.js")),
    ("Flask", ("flask",)),
    ("FastAPI", ("fastapi",)),
    ("Django", ("django",)),
    ("Spring Boot", ("spring boot", "springboot")),
    ("PostgreSQL", ("postgresql", "postgres")),
    ("MySQL", ("mysql",)),
    ("MongoDB", ("mongodb",)),
    ("Redis", ("redis",)),
    ("Kafka", ("kafka", "apache kafka")),
    ("RabbitMQ", ("rabbitmq",)),
    ("GraphQL", ("graphql",)),
    ("REST API", ("rest api", "restful", "rest apis")),
    ("gRPC", ("grpc",)),
    ("Microservices", ("microservices", "microservice")),
    ("System Design", ("system design",)),
    ("Distributed Systems", ("distributed systems", "distributed system")),
    ("Docker", ("docker",)),
    ("Kubernetes", ("kubernetes", "k8s")),
    ("Terraform", ("terraform",)),
    ("AWS", ("aws", "amazon web services")),
    ("GCP", ("gcp", "google cloud", "google cloud platform")),
    ("Azure", ("azure", "microsoft azure")),
    ("CI/CD", ("ci/cd", "cicd", "github actions", "jenkins")),
    ("Linux", ("linux",)),
    ("Git", ("git",)),
    ("Pytest", ("pytest",)),
    ("Jest", ("jest",)),
    ("Unit Testing", ("unit testing", "unit tests")),
    ("Machine Learning", ("machine learning",)),
    ("Deep Learning", ("deep learning",)),
    ("NLP", ("nlp", "natural language processing")),
    ("LLM", ("llm", "llms", "large language model", "large language models")),
    ("PyTorch", ("pytorch",)),
    ("TensorFlow", ("tensorflow",)),
    ("Scikit-learn", ("scikit-learn", "sklearn")),
    ("Pandas", ("pandas",)),
    ("NumPy", ("numpy",)),
    ("Apache Spark", ("spark", "pyspark", "apache spark")),
    ("Airflow", ("airflow", "apache airflow")),
    ("BigQuery", ("bigquery",)),
    ("ETL", ("etl",)),
    ("OAuth", ("oauth", "oauth2", "oauth 2.0")),
    ("JWT", ("jwt", "json web token")),
    ("WebSockets", ("websocket", "websockets")),
]

# Precompile strict token boundaries supporting punctuation inside skills like C++, C#, Node.js, CI/CD
_COMPILED_SKILLS: List[Tuple[str, Tuple[re.Pattern, ...]]] = [
    (
        canonical,
        tuple(
            re.compile(rf"(?<![a-z0-9_+#]){re.escape(alias)}(?![a-z0-9_+#])")
            for alias in aliases
        ),
    )
    for canonical, aliases in CANONICAL_SKILLS
]


def extract_canonical_skills(text: str) -> List[str]:
    """Deterministically extracts canonical technical keywords actually present in text."""
    if not text or not isinstance(text, str):
        return []
    lowered = text.lower()
    found: List[str] = []
    for canonical, patterns in _COMPILED_SKILLS:
        if any(pat.search(lowered) for pat in patterns):
            found.append(canonical)
    return found


def analyze_resume_vs_jd(
    resume_text: str,
    job_description: str = "",
    target_role: str = "",
) -> Dict[str, Any]:
    """
    Performs deterministic keyword matching between extracted resume text and a job description.
    Never invents scores, skills, or matches; returns available=False when no JD keywords exist.
    """
    resume_skills = extract_canonical_skills(resume_text)
    jd_source = job_description.strip() if isinstance(job_description, str) else ""
    jd_keywords = extract_canonical_skills(jd_source)

    if not jd_keywords:
        return {
            "available": False,
            "method": "deterministic_keyword_match_v1",
            "jd_keyword_count": 0,
            "matched_keywords": [],
            "missing_keywords": [],
            "resume_skills": resume_skills,
            "match_percentage": None,
        }

    resume_set = set(resume_skills)
    matched = [kw for kw in jd_keywords if kw in resume_set]
    missing = [kw for kw in jd_keywords if kw not in resume_set]
    match_pct = round((len(matched) / len(jd_keywords)) * 100)

    return {
        "available": True,
        "method": "deterministic_keyword_match_v1",
        "jd_keyword_count": len(jd_keywords),
        "matched_keywords": matched,
        "missing_keywords": missing,
        "resume_skills": resume_skills,
        "match_percentage": match_pct,
    }
