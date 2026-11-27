"""Unit tests for verge3d-mcp core utilities (no external network required)."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from verge3d_mcp.app_manager import (
    _extract_dialog_error,
    _extract_download_url,
    _extract_settings_js,
    _extract_update_dialog_info,
)
from verge3d_mcp.assets import compress_or_decompress_lzma, inspect_gltf_asset
from verge3d_mcp.config import load_config
from verge3d_mcp.puzzles import summarize_puzzles_xml
from verge3d_mcp.server import mcp


@pytest.mark.asyncio
async def test_mcp_tool_resource_prompt_registration():
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert len(tool_names) >= 35
    for expected in (
        "verge3d_server_status",
        "verge3d_create_app",
        "verge3d_get_app_settings",
        "verge3d_puzzles_read",
        "verge3d_puzzles_save",
        "verge3d_blender_export",
        "verge3d_blender_sneak_peek",
        "verge3d_blender_configure_camera",
        "verge3d_blender_add_clipping_plane",
        "verge3d_inspect_gltf",
        "verge3d_compress_lzma",
        "verge3d_compress_ktx2",
        "verge3d_compose_single_html",
        "verge3d_create_native_app",
        "verge3d_create_scorm_package",
        "verge3d_network",
        "verge3d_asset_store",
        "verge3d_integration_snippets",
    ):
        assert expected in tool_names, f"Missing expected tool: {expected}"

    resources = await mcp.list_resources()
    templates = await mcp.list_resource_templates()
    assert len(resources) + len(templates) >= 6

    prompts = await mcp.list_prompts()
    assert len(prompts) == 3


def test_html_parsers():
    err_html = '<div id="diaError"><div class="dialog-text">App already exists.</div></div>'
    assert _extract_dialog_error(err_html) == "App already exists."
    assert _extract_dialog_error("<div>OK</div>") is None

    dl_html = '<a href="/dist/demo_app.zip">Download</a>'
    assert _extract_download_url(dl_html) == "/dist/demo_app.zip"

    settings_html = """
    <script>
    const settingsJS = {"title": "Hello", "offlinePWA": "false", "webglErrorMsg": "No &lt;b&gt;WebGL&lt;/b&gt;"}
    </script>
    """
    parsed = _extract_settings_js(settings_html)
    assert parsed["title"] == "Hello"
    assert parsed["webglErrorMsg"] == "No <b>WebGL</b>"

    upd_html = """
    <input type="checkbox" name="module" value="v3d.js" checked>
    <input type="checkbox" name="file" value="app.js" checked>
    """
    upd = _extract_update_dialog_info(upd_html)
    assert upd["needs_update"] is True
    assert upd["modules"] == [{"name": "v3d.js", "checked": True}]
    assert upd["files"] == [{"name": "app.js", "checked": True}]


def test_puzzles_xml_summary():
    xml = """\
    <xml xmlns="http://www.w3.org/1999/xhtml">
      <tab name="init" type="InitTab" active="false">
        <block type="initSettings" id="b1">
          <field name="LOAD_COMP_ASSETS">TRUE</field>
          <field name="FULLSCREEN">TRUE</field>
        </block>
      </tab>
      <tab name="main" type="MainTab" active="true">
        <variables>
          <variable id="v1">selected_color</variable>
        </variables>
        <block type="procedures_defnoreturn" id="p1">
          <field name="NAME">apply_color</field>
        </block>
        <block type="whenClicked" id="c1"></block>
      </tab>
    </xml>
    """
    summary = summarize_puzzles_xml(xml)
    assert summary["tab_count"] == 2
    assert summary["variables"] == ["selected_color"]
    assert summary["procedures"] == ["apply_color"]
    assert summary["init_settings"]["LOAD_COMP_ASSETS"] == "TRUE"
    assert summary["total_blocks"] == 3


def test_gltf_glb_and_lzma_roundtrip(tmp_path: Path):
    sample_gltf = {
        "asset": {"version": "2.0", "generator": "Verge3D for Blender"},
        "extensionsUsed": ["S8S_v3d_lights", "S8S_v3d_camera_data"],
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": "HeroMesh", "mesh": 0},
            {"name": "MainCamera", "camera": 0},
        ],
        "meshes": [{"name": "HeroMeshData", "primitives": []}],
        "materials": [{"name": "LeatherMat"}],
        "cameras": [
            {
                "name": "MainCamera",
                "type": "perspective",
                "extensions": {
                    "S8S_v3d_camera_data": {"controls": "ORBIT", "orbitTarget": [0, 0, 0]}
                },
            }
        ],
        "animations": [{"name": "OpenDoor", "channels": [{}], "samplers": [{}]}],
        "extensions": {
            "S8S_v3d_lights": {
                "lights": [{"name": "Sun", "type": "directional", "intensity": 2.0, "useShadow": True}]
            }
        },
    }

    # Test .gltf + .gltf.xz
    gltf_path = tmp_path / "scene.gltf"
    gltf_path.write_text(json.dumps(sample_gltf), encoding="utf-8")

    cfg = load_config()
    info = inspect_gltf_asset(cfg, file_path=str(gltf_path))
    assert info["file"]["format"] == "gltf"
    assert info["objects"]["mesh_objects"] == ["HeroMesh"]
    assert info["materials"] == ["LeatherMat"]
    assert info["cameras"][0]["controls"] == "ORBIT"
    assert info["lights"][0]["name"] == "Sun"
    assert info["animations"][0]["name"] == "OpenDoor"

    comp = compress_or_decompress_lzma(str(gltf_path))
    xz_path = Path(comp["output"])
    assert xz_path.is_file()
    info_xz = inspect_gltf_asset(cfg, file_path=str(xz_path))
    assert info_xz["file"]["lzma_compressed"] is True
    assert info_xz["materials"] == ["LeatherMat"]

    decomp = compress_or_decompress_lzma(str(xz_path), str(tmp_path / "restored.gltf"), decompress=True)
    assert Path(decomp["output"]).read_text(encoding="utf-8") == gltf_path.read_text(encoding="utf-8")

    # Test .glb binary parsing
    json_bytes = json.dumps(sample_gltf).encode("utf-8")
    pad = (4 - (len(json_bytes) % 4)) % 4
    json_bytes += b" " * pad
    total_len = 12 + 8 + len(json_bytes)
    glb_bytes = (
        b"glTF"
        + struct.pack("<II", 2, total_len)
        + struct.pack("<I4s", len(json_bytes), b"JSON")
        + json_bytes
    )
    glb_path = tmp_path / "scene.glb"
    glb_path.write_bytes(glb_bytes)
    info_glb = inspect_gltf_asset(cfg, file_path=str(glb_path))
    assert info_glb["file"]["format"] == "glb"
    assert info_glb["objects"]["mesh_objects"] == ["HeroMesh"]
