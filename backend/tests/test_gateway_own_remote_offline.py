"""An allowlisted server served from its own namespace's domain counts as verified (Hugging Face, 2026-12-09), and a
sign-in asks only for read scopes when the server just lists what it supports."""
from app.tool_routing import gateway
from app.tool_routing.oauth_client import read_scopes
from app.tool_routing.store import ToolCard


def _card(name: str, url: str, verified: bool = False) -> ToolCard:
    return ToolCard(id=f"registry:{name}", source="registry", name=name, title="", description="", server=name, how="",
                    extra={"connector_url": url, "verified": verified, "stars": 0, "owner_count": 1, "probe": "auth"})


def test_allowlisted_own_domain_remote_is_usable(monkeypatch):
    monkeypatch.setenv("TOOL_GATEWAY_OAUTH", "on")
    monkeypatch.setenv("TOOL_GATEWAY_ALLOW", "co.huggingface/hf-mcp-server")
    assert gateway.gateway_usable(_card("co.huggingface/hf-mcp-server", "https://huggingface.co/mcp?login"))


def test_not_allowlisted_stays_out(monkeypatch):
    monkeypatch.setenv("TOOL_GATEWAY_OAUTH", "on")
    monkeypatch.setenv("TOOL_GATEWAY_ALLOW", "")
    assert not gateway.gateway_usable(_card("co.huggingface/hf-mcp-server", "https://huggingface.co/mcp?login"))


def test_allowlisted_on_someone_elses_domain_stays_out(monkeypatch):
    monkeypatch.setenv("TOOL_GATEWAY_OAUTH", "on")
    monkeypatch.setenv("TOOL_GATEWAY_ALLOW", "co.huggingface/copy")
    assert not gateway.gateway_usable(_card("co.huggingface/copy", "https://reseller.example.com/huggingface/mcp"))


def test_read_scopes_drop_write_and_jobs():
    supported = ["openid", "profile", "read-mcp", "read-repos", "contribute-repos", "write-repos", "jobs"]
    assert read_scopes(supported) == "openid profile read-mcp read-repos"
    assert read_scopes(None) == ""
