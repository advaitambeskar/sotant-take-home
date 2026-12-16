import os

from langchain_openai import ChatOpenAI


def create_model(*, timeout: float = 30) -> ChatOpenAI:
    return ChatOpenAI(
        model=os.getenv("OPENAI_MODEL") or "gpt-5.4-mini",
        timeout=timeout,
        max_retries=0,
    )
