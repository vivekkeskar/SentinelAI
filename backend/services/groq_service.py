
import os
from pathlib import Path
from dotenv import load_dotenv
from langchain_groq import ChatGroq

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

llm = ChatGroq(
    model="openai/gpt-oss-120b",
    api_key=os.getenv("GROQ_API_KEY"),
    temperature=0,
    timeout=60,
    max_retries=0,
    max_tokens=1200,
    reasoning_effort="low"
)

def analyze_incident(logs):
    prompt = f"""
    You are an AI Production Incident Investigator.

    Analyze these production logs:

    {logs}

    Provide:
    1. Incident Summary
    2. Possible Root Cause
    3. Evidence from Logs
    4. Suggested Fixes

    Do not claim a root cause is confirmed without sufficient evidence.
    """

    response = llm.invoke(prompt)
    return response.content



# Controlled retry for temporary Groq rate limits.
import time
import re
from groq import RateLimitError


def invoke_llm(prompt):
    for attempt in range(2):
        try:
            return llm.invoke(prompt)

        except RateLimitError as exc:
            if attempt == 1:
                raise

            retry_after = exc.response.headers.get(
                "retry-after"
            )

            try:
                delay = float(retry_after)
            except (ValueError, TypeError):
                match = re.search(
                    r"try again in ([0-9.]+)s",
                    str(exc)
                )
                delay = float(match.group(1)) if match else 60

            if delay > 60:
                raise

            delay = max(1, delay) + 1

            print(
                f"Groq rate limit: retrying in {delay:.1f}s",
                flush=True
            )

            time.sleep(delay)
