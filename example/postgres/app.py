"""A follow-up assistant: hand it something to do later or keep an eye on,
and it comes back on its own. The web app serves the API and the chat UI on
http://localhost:8000, and runs sessions too, beside the workers. The workers
take the agent from here: every process that runs sessions must have the same
agents."""

import hashlib
import os
import socket
from html.parser import HTMLParser

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel

from minimal_agent import LLM, Agent, App
from minimal_agent.tools import BaseTool, ToolContext
from minimal_agent.tools.builtin import (
    CancelSleep,
    CancelWait,
    CurrentTime,
    Event,
    Sleep,
    WaitFor,
)

load_dotenv()

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://agents:agents@localhost:54330/agents"
)

PAGE_TEXT_LIMIT = 4000

PROMPT = """\
You are a follow-up assistant. People hand you things to do later or to keep
an eye on, and you come back to them on your own:

- Reminders ("remind me Friday at 9"): sleep until then, then write the
  reminder.
- Watching a page ("tell me when this page changes"): read it with
  fetch_page and note its fingerprint. Sleep, read it again, and compare.
  When the fingerprint changes, say what changed. Check as often as asked,
  and no more than every 30 minutes unless told otherwise.
- Events ("tell me when the api deploy finishes"): wait_for the event, then
  say what happened.

You have one alarm per chat: a new sleep replaces the one booked, so book the
earliest thing you need to do. Always say what you booked and when you'll be
back. Keep replies short.

Several workers share your chats, so each run may happen on a different
machine. Call hostname when asked where you are.
"""


class FetchPageInput(BaseModel):
    """Read a web page: its text, without the HTML, after a fingerprint that
    changes whenever the text does."""

    url: str


class FetchPage(BaseTool[FetchPageInput, str]):
    name = "fetch_page"
    input_schema = FetchPageInput
    is_read_only = True

    async def invoke(self, args: FetchPageInput, ctx: ToolContext) -> str:
        async with httpx.AsyncClient(follow_redirects=True, timeout=20) as http:
            response = await http.get(args.url)
            response.raise_for_status()
        text = page_text(response.text)
        fingerprint = hashlib.sha256(text.encode()).hexdigest()[:12]
        return f"fingerprint: {fingerprint}\n\n{text[:PAGE_TEXT_LIMIT]}"


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.words: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs) -> None:
        if tag in ("script", "style"):
            self._skipping += 1

    def handle_endtag(self, tag) -> None:
        if tag in ("script", "style") and self._skipping:
            self._skipping -= 1

    def handle_data(self, data) -> None:
        if not self._skipping:
            self.words.extend(data.split())


def page_text(html: str) -> str:
    parser = _TextParser()
    parser.feed(html)
    return " ".join(parser.words)


class HostnameInput(BaseModel):
    """The name of the machine running you right now: which worker this is."""


class Hostname(BaseTool[HostnameInput, str]):
    name = "hostname"
    input_schema = HostnameInput
    is_read_only = True

    async def invoke(self, args: HostnameInput, ctx: ToolContext) -> str:
        return socket.gethostname()


deploys = Event(
    "deploy.finished",
    "A deploy finished. The text says whether it worked",
    key="the service's name, such as api or web",
)

llm = LLM(
    model=os.environ.get("LLM_MODEL", "gpt-6.1-terra"),
    backend=os.environ.get("LLM_BACKEND", "openai"),
    api_key=os.environ["OPENAI_API_KEY"],
)

agent = Agent(
    llm=llm,
    tools=[
        FetchPage(),
        CurrentTime(),
        Sleep(),
        CancelSleep(),
        WaitFor([deploys]),
        CancelWait(),
        Hostname(),
    ],
    prompt=PROMPT,
)

app = App(agents=agent, database=DATABASE_URL)

if __name__ == "__main__":
    app.serve()
