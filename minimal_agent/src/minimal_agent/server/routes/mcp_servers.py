"""MCP servers set from the UI's Settings. Their tools reach every agent
from its next run."""

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Path, Response

from ..deps import get_mcp_servers
from ..schemas import MCPServerEntry, MCPServerInfo, MCPServerList

router = APIRouter(prefix="/mcp-servers", tags=["settings"])

ServerName = Path(pattern=r"^[a-zA-Z0-9_-]+$")


def _required(mcp):
    if mcp is None:
        raise HTTPException(
            status_code=501,
            detail='MCP support needs the mcp extra: pip install "mini-agent-kit[mcp]"',
        )
    return mcp


@router.get("", response_model=MCPServerList)
async def list_mcp_servers(mcp=Depends(get_mcp_servers)):
    if mcp is None:
        return MCPServerList(available=False, servers=[])
    return MCPServerList(
        available=True,
        servers=[MCPServerInfo(**asdict(s)) for s in mcp.status()],
    )


@router.put("/{name}", response_model=MCPServerInfo)
async def save_mcp_server(
    entry: MCPServerEntry,
    name: str = ServerName,
    mcp=Depends(get_mcp_servers),
):
    """Connect to the server, then save it (adding it, or replacing the one
    of that name). 400 with the error if it doesn't connect; nothing is
    saved then."""
    status = await _required(mcp).add(name, entry.saved())
    if not status.connected:
        raise HTTPException(status_code=400, detail=status.error)
    return MCPServerInfo(**asdict(status))


@router.delete("/{name}", status_code=204)
async def remove_mcp_server(name: str = ServerName, mcp=Depends(get_mcp_servers)):
    try:
        await _required(mcp).remove(name)
    except KeyError:
        raise HTTPException(404, detail=f"No MCP server {name!r}") from None
    return Response(status_code=204)


@router.post("/{name}/reconnect", response_model=MCPServerInfo)
async def reconnect_mcp_server(name: str = ServerName, mcp=Depends(get_mcp_servers)):
    """Close the connection and open it again: after the server changed, or
    its connection dropped."""
    try:
        status = await _required(mcp).reconnect(name)
    except KeyError:
        raise HTTPException(404, detail=f"No MCP server {name!r}") from None
    return MCPServerInfo(**asdict(status))
