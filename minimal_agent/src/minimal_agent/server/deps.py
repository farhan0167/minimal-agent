"""FastAPI dependencies — typed access to the App's state from routes.

Routes never import the App class (that would be circular: the App
includes the routers); they reach its instance state through request.app.
"""

from fastapi import Request

from ..agent import Agent, SessionManager
from ..llm import LLMRegistry
from ..llm.local_server import LocalServerStore
from ..sessions import SessionClient
from .session_defaults import SessionDefaults


def get_agents(request: Request) -> dict[str, Agent]:
    return request.app.agents


def get_manager(request: Request) -> SessionManager:
    return request.app.session_manager


def get_client(request: Request) -> SessionClient:
    return request.app.client


def get_llms(request: Request) -> LLMRegistry:
    return request.app.llms


def get_session_defaults(request: Request) -> SessionDefaults:
    return request.app.session_defaults


def get_local_server(request: Request) -> LocalServerStore:
    return request.app.local_server


def get_mcp_servers(request: Request):
    """The App's MCPServers, or None without the mcp extra."""
    return request.app.mcp_servers
