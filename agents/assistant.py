from datetime import UTC, datetime
from functools import cache

from langchain.agents import create_agent
from langchain.tools import tool

from agents.model import create_model


@tool
def current_utc_time() -> str:
    """Get the current date and time in UTC."""
    return datetime.now(UTC).isoformat(timespec="seconds")


@cache
def get_agent():
    return create_agent(
        model=create_model(),
        tools=[current_utc_time],
        system_prompt=(
            "Answer concisely in plain text. "
            "Use the current_utc_time tool for questions about the current date or time."
        ),
    )


def run_agent(prompt: str) -> str:
    result = get_agent().invoke(
        {"messages": [{"role": "user", "content": prompt}]},
        config={"recursion_limit": 8},
    )
    return result["messages"][-1].text.strip()
