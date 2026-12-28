import asyncio

from minimal_agent.postgres import PostgresSettings


async def open_settings(connect) -> PostgresSettings:
    settings = PostgresSettings(await connect())
    await settings.open()
    return settings


async def test_a_setting_is_kept_until_deleted(connect):
    settings = await open_settings(connect)

    await settings.set("mcp", {"mcpServers": {}})
    assert await settings.get("mcp") == {"mcpServers": {}}

    await settings.delete("mcp")
    assert await settings.get("mcp") is None


async def test_this_processes_listeners_hear_a_change_when_set_returns(connect):
    settings = await open_settings(connect)
    heard = []

    async def listener(value):
        heard.append(value)

    settings.subscribe("mcp", listener)
    await settings.set("mcp", 1)

    assert heard == [1]


async def test_a_change_reaches_the_listeners_of_another_process(connect):
    writer = await open_settings(connect)
    reader = await open_settings(connect)
    heard: asyncio.Queue = asyncio.Queue()

    async def listener(value):
        await heard.put(value)

    reader.subscribe("local_server", listener)

    await writer.set("local_server", {"base_url": "http://localhost:1234/v1"})
    assert await asyncio.wait_for(heard.get(), 2) == {
        "base_url": "http://localhost:1234/v1"
    }

    await writer.delete("local_server")
    assert await asyncio.wait_for(heard.get(), 2) is None
