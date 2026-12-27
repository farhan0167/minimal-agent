import stat

import pytest

from minimal_agent.settings_store import FileSettings, MemorySettings


async def test_a_setting_is_saved_in_its_own_file(tmp_path):
    store = FileSettings(tmp_path)
    assert await store.get("mcp") is None

    await store.set("mcp", {"mcpServers": {}})

    assert await store.get("mcp") == {"mcpServers": {}}
    assert await FileSettings(tmp_path).get("mcp") == {"mcpServers": {}}
    assert stat.S_IMODE((tmp_path / "mcp.json").stat().st_mode) == 0o600


async def test_an_existing_file_becomes_private_when_saved(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text("{}")
    path.chmod(0o644)

    await FileSettings(tmp_path).set("mcp", {"mcpServers": {}})

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.fixture(params=["file", "memory"])
def store(request, tmp_path):
    return FileSettings(tmp_path) if request.param == "file" else MemorySettings()


async def test_listeners_hear_each_change_until_they_unsubscribe(store):
    heard = []

    async def listener(value):
        heard.append(value)

    unsubscribe = store.subscribe("local_server", listener)
    await store.set("local_server", {"base_url": "http://localhost:1/v1"})
    await store.set("mcp", {"mcpServers": {}})
    await store.delete("local_server")
    unsubscribe()
    await store.set("local_server", {"base_url": "http://localhost:2/v1"})

    assert heard == [{"base_url": "http://localhost:1/v1"}, None]


async def test_a_saved_value_is_a_copy(store):
    value = {"mcpServers": {}}
    await store.set("mcp", value)
    value["mcpServers"]["x"] = {}

    assert await store.get("mcp") == {"mcpServers": {}}


async def test_a_failing_listener_neither_fails_the_save_nor_stops_the_rest(
    store, caplog
):
    heard = []

    async def broken(value):
        raise RuntimeError("boom")

    async def after(value):
        heard.append(value)

    store.subscribe("mcp", broken)
    store.subscribe("mcp", after)

    await store.set("mcp", {"mcpServers": {}})

    assert await store.get("mcp") == {"mcpServers": {}}
    assert heard == [{"mcpServers": {}}]
    assert "'mcp' setting" in caplog.text


async def test_a_save_that_fails_leaves_the_old_file_whole(tmp_path):
    store = FileSettings(tmp_path)
    await store.set("mcp", {"mcpServers": {}})

    with pytest.raises(TypeError):
        await store.set("mcp", {"not json": object()})

    assert await store.get("mcp") == {"mcpServers": {}}
    assert [p.name for p in tmp_path.iterdir()] == ["mcp.json"]
    assert stat.S_IMODE((tmp_path / "mcp.json").stat().st_mode) == 0o600
