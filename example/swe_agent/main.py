"""A software-engineer agent, served in the browser.

Full read/write/shell toolset plus sub-agent spawning. Run it with:

    uv run main.py        # → http://localhost:8000

Set your API key in the environment (or a .env file in this directory) first —
see .env.example.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

from minimal_agent import LLM, Agent, App, LocalFiles, LocalShell
from minimal_agent.tools.builtin import (
    AskUser,
    CancelSleep,
    EditFile,
    Glob,
    Grep,
    JobOutput,
    ReadFile,
    RunShell,
    Sleep,
    SpawnAgents,
    StartJob,
    StopJob,
    WebExtract,
    WebSearch,
    WriteFile,
)

load_dotenv()

workspace = Path.cwd()

llm = LLM(
    model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
    backend=os.environ.get("LLM_BACKEND", "openai"),
    api_key=os.environ["OPENAI_API_KEY"],
)

tools = [
    ReadFile(),
    EditFile(),
    WriteFile(),
    RunShell(),
    StartJob(),
    JobOutput(),
    StopJob(),
    Grep(),
    Glob(),
    WebSearch(),
    WebExtract(),
    Sleep(),
    CancelSleep(),
    AskUser(),
]

# The spawn_agents tool fans work out to concurrent sub-agents, each with the
# same toolset, all recorded under this session.
spawn_agents = SpawnAgents(llm=llm, available_tools={tool.name: tool for tool in tools})

# Every session works on this folder: its files, and a shell of its own that
# starts here.
agent = Agent(
    llm=llm,
    tools=[*tools, spawn_agents],
    files=lambda session_id: LocalFiles(workspace),
    shell=lambda session_id: LocalShell(workspace),
    skills_from=workspace,
)

app = App(agents=agent)

if __name__ == "__main__":
    app.serve()
