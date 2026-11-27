"""Regression tests for bugs found in the live review (no App Manager/Blender required)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import httpx
import pytest

from verge3d_mcp import server
from verge3d_mcp.app_manager import (
    AppManagerClient,
    AppManagerError,
    _check_response,
    _extract_dialog_error,
    _extract_network_keys,
    _extract_published_urls,
    _major_minor,
)
from verge3d_mcp.apps import _find_puzzles_html, _sort_htmls
from verge3d_mcp.assets import inspect_gltf_asset
from verge3d_mcp.config import load_config
from verge3d_mcp.puzzles import save_app_puzzles

try:
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]


# --- App Manager error detection -------------------------------------------------

DIALOG_ERROR = """
<div class="dialog-bg" id="diaError"><div class="dialog"><div class="dialog-content">
  <div class="dialog-text">
    Could not <div class="inner">find</div> application <b>foo</b>
  </div>
  <button id="diaErrorOk" class="button">Got it!</button>
</div></div></div>
"""

PAGE_ERROR = """
<html><body><table class="network-directory"><tbody><tr><td colspan=2>
  <div class="error-message">
    NET_ERROR: Unable to connect to Verge3D Network
  </div>
</td></tr></tbody></table></body></html>
"""


def test_dialog_error_with_nested_markup_is_not_truncated():
    assert _extract_dialog_error(DIALOG_ERROR) == "Could not find application foo"


def test_page_mode_error_template_is_detected():
    assert "Unable to connect" in (_extract_dialog_error(PAGE_ERROR) or "")


def test_check_response_prefers_dialog_text_over_http_400():
    req = httpx.Request("GET", "http://x/update_app")
    r = httpx.Response(400, text=DIALOG_ERROR, request=req)
    with pytest.raises(AppManagerError, match="Could not find application foo"):
        _check_response(r)


def test_check_response_plain_http_error():
    req = httpx.Request("GET", "http://x/network/status")
    r = httpx.Response(502, text="Bad gateway", request=req)
    with pytest.raises(AppManagerError, match="HTTP 502"):
        _check_response(r)


# --- Verge3D Network parsing ---------------------------------------------------------

NETWORK_STATUS = """
<input type="checkbox" value="user123/my_app" class="netcheckboxdir" onClick="toggleDir(this)">
<input type="checkbox" value="user123/my_app/my%20app.html" class="netcheckbox">
<input type="checkbox" value="user123/my_app/my_app.gltf" class="netcheckbox">
<a href="https://cdn.soft8soft.com/user123/my_app/my%20app.html">x</a>
"""

PUBLISHED = """
<a href="https://cdn.soft8soft.com/u/app/app.html" target="_blank"><span class="app-icon app-icon-html-main published-app-icon"></span>https://v3d.net/abc</a>
<a href="http://twitter.com/share?url=https://cdn.soft8soft.com/u/app/app.html&text=Check" target="_blank"></a>
"""


def test_network_status_keys_are_parsed_and_unquoted():
    assert _extract_network_keys(NETWORK_STATUS) == [
        "user123/my_app/my app.html",
        "user123/my_app/my_app.gltf",
    ]


def test_network_upload_urls_ignore_share_links():
    assert _extract_published_urls(PUBLISHED) == [
        {"url": "https://cdn.soft8soft.com/u/app/app.html", "short_url": "https://v3d.net/abc"}
    ]


def test_major_minor():
    assert _major_minor("4.14.0") == (4, 14)
    assert _major_minor("4.4.0") != _major_minor("4.14.0")


# --- Tool error reporting & JSON ------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_errors_carry_readable_message(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("VERGE3D_APPS_DIR", str(tmp_path))
    with pytest.raises(ToolError) as excinfo:
        await server.mcp.call_tool("verge3d_get_app_info", {"app_name": "does_not_exist"})
    msg = str(excinfo.value)
    assert "does_not_exist" in msg and "not found" in msg


def test_json_output_has_no_non_finite_numbers():
    out = server._json({"max": math.inf, "min": -math.inf, "n": math.nan, "ok": 1.5})
    data = json.loads(out)  # strict parse would fail on Infinity/NaN tokens
    assert data == {"max": "Infinity", "min": "-Infinity", "n": "NaN", "ok": 1.5}
    assert "Infinity," not in out.replace('"Infinity"', "")


# --- glTF inspector ---------------------------------------------------------------------


def test_inspect_gltf_reads_real_verge3d_extensions(tmp_path: Path):
    gltf = {
        "asset": {"version": "2.0"},
        "extensionsUsed": ["S8S_v3d_camera", "S8S_v3d_lights", "S8S_v3d_node"],
        "extensions": {
            "S8S_v3d_lights": {
                "lights": [{"name": "Lamp", "type": "point", "intensity": 100.0,
                            "shadow": {"enabled": True, "mapSize": 512}}]
            }
        },
        "cameras": [{"name": "Camera", "type": "perspective",
                     "extensions": {"S8S_v3d_camera": {"controls": "ORBIT",
                                                        "orbitTarget": [0, 0, 0],
                                                        "orbitMaxDistance": 20.0}}}],
        "nodes": [{"name": "Camera", "camera": 0}],
    }
    p = tmp_path / "scene.gltf"
    p.write_text(json.dumps(gltf), encoding="utf-8")
    res = inspect_gltf_asset(load_config(), file_path=str(p))
    assert res["cameras"][0]["controls"] == "ORBIT"
    assert res["cameras"][0]["orbit_max_distance"] == 20.0
    assert res["lights"][0]["shadow_enabled"] is True
    assert "S8S_v3d_camera" in res["verge3d_extensions"]


# --- Apps --------------------------------------------------------------------------------


def test_puzzles_html_is_first_puzzles_based_file(tmp_path: Path):
    (tmp_path / "index.html").write_text("<html>plain landing page</html>")
    (tmp_path / "recliner.html").write_text("<html><!-- __V3D_PUZZLES__ --></html>")
    htmls = list(tmp_path.glob("*.html"))
    assert _sort_htmls("recliner", htmls)[0].name == "index.html"
    assert _find_puzzles_html("recliner", htmls).name == "recliner.html"


# --- App settings validation ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_app_settings_rejects_unknown_and_non_media_image_keys(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("VERGE3D_APPS_DIR", str(tmp_path))
    (tmp_path / "app1").mkdir()
    client = AppManagerClient(load_config())

    async def fake_get(app_name: str):
        return {"title": "Old", "offlinePWA": "false"}

    monkeypatch.setattr(client, "get_app_settings", fake_get)
    with pytest.raises(AppManagerError, match="Unknown app setting"):
        await client.save_app_settings("app1", {"titel": "typo"})
    with pytest.raises(AppManagerError, match="media/"):
        await client.save_app_settings("app1", {"favicon48": "https://example.com/x.png"})
    res = await client.save_app_settings("app1", {"title": "Old"})
    assert res["saved"] is False and res["unchanged_keys"] == ["title"]


# --- Puzzles save -----------------------------------------------------------------------------


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

    async def save_puzzles(self, xml_url, xml_content, code_url, js_content):
        self.calls.append((xml_url, xml_content, code_url, js_content))
        return {"saved": True}


@pytest.mark.asyncio
async def test_puzzles_save_keeps_existing_js_and_rejects_bad_filenames(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("VERGE3D_APPS_DIR", str(tmp_path))
    app = tmp_path / "app1"
    app.mkdir()
    (app / "visual_logic.js").write_text("// compiled by editor", encoding="utf-8")
    (app / "app1.html").write_text("<!-- __V3D_PUZZLES__ -->", encoding="utf-8")
    fake = _FakeClient()
    cfg = load_config()

    res = await save_app_puzzles(fake, cfg, "app1", xml_content="<xml></xml>")  # type: ignore[arg-type]
    assert fake.calls[0][3] == "// compiled by editor"
    assert res["js_updated"] is False and res["puzzles_editor_url"].endswith("app1.html?logic=visual_logic.xml")

    with pytest.raises(ValueError, match="plain"):
        await save_app_puzzles(fake, cfg, "app1", xml_content="<xml/>", xml_filename="../x.xml")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="root element"):
        await save_app_puzzles(fake, cfg, "app1", xml_content="<category/>")  # type: ignore[arg-type]
