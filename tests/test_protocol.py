import json
import sys
from urllib.parse import parse_qs, urlparse

import anyio
import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from flin_gtm_mcp import __version__


async def test_real_stdio_handshake_tools_and_validation():
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "flin_gtm_mcp"],
        env={"FLIN_GTM_CREDENTIALS_FILE": "", "FLIN_GTM_CLIENT_ID": "", "FLIN_GTM_CLIENT_SECRET": ""},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        response = await session.list_tools()
        tools = {tool.name: tool for tool in response.tools}
        assert len(tools) == 37
        assert "gtm_get_live_version" in tools
        for name, tool in tools.items():
            assert tool.annotations.destructiveHint is False
            if name not in {"gtm_authenticate", "start_google_login"}:
                assert tool.annotations.readOnlyHint is True
        assert all(
            not any(x in name for x in ("publish", "delete", "update", "create")) for name in tools
        )
        local = await session.call_tool("connection_status", {})
        assert not local.isError
        state = local.structuredContent or json.loads(local.content[0].text)
        assert state["server_version"] == __version__
        assert state["configuration_status"] == "incomplete"
        assert state["live_access"] == "not_checked"
        status = await session.call_tool("gtm_auth_status", {})
        assert not status.isError
        bad = await session.call_tool("gtm_get_tag", {"path": "https://evil.example"})
        assert bad.isError
        missing_auth = await session.call_tool("gtm_list_accounts", {})
        assert missing_auth.isError

        assert len((await session.list_prompts()).prompts) == 3
        assert len((await session.list_resources()).resources) == 2
        assert len((await session.list_resource_templates()).resourceTemplates) == 2
        guide = await session.read_resource("gtm://best-practices")
        assert "untrusted" in guide.contents[0].text
        prompt = await session.get_prompt("audit_container", {"container_path": "accounts/1/containers/2"})
        assert "gtm_get_live_version" in prompt.messages[0].content.text
        bad = await session.call_tool("gtm_get_folder_entities", {"path": "accounts/1:publish"})
        assert bad.isError
        bad = await session.call_tool("gtm_lookup_container", {"tag_id": "GTM-A", "destination_id": "AW-1"})
        assert bad.isError


async def test_stdio_starts_login_without_waiting_for_callback():
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "flin_gtm_mcp"],
        env={"FLIN_GTM_CLIENT_ID": "synthetic.apps.googleusercontent.com",
             "FLIN_GTM_CLIENT_SECRET": "synthetic-secret"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        with anyio.fail_after(10):
            response = await session.call_tool("start_google_login", {})
        assert not response.isError
        result = response.structuredContent or json.loads(response.content[0].text)
        assert "synthetic-secret" not in json.dumps(result)
        parsed = urlparse(result["authorization_url"])
        assert (parsed.scheme, parsed.netloc) == ("https", "accounts.google.com")
        query = parse_qs(parsed.query)
        login_id = {"login_id": result["login_id"]}
        status = await session.call_tool("google_login_status", login_id)
        assert not status.isError
        state = status.structuredContent or json.loads(status.content[0].text)
        assert state["login_status"] == "pending"
        async with httpx.AsyncClient(trust_env=False) as client:
            denied = await client.get(query["redirect_uri"][0],
                                      params={"state": query["state"][0], "error": "access_denied"})
            assert denied.status_code == 400
        with anyio.fail_after(10):
            while True:
                status = await session.call_tool("google_login_status", login_id)
                state = status.structuredContent or json.loads(status.content[0].text)
                if state["login_status"] == "failed":
                    break
                await anyio.sleep(0.01)
        assert not state["authenticated"]
