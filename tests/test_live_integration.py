"""Live end-to-end integration tests against the running Verge3D App Manager and Blender."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from verge3d_mcp import server as srv
from verge3d_mcp.app_manager import AppManagerClient
from verge3d_mcp.config import load_config


async def _is_live_ready() -> bool:
    cfg = load_config()
    client = AppManagerClient(cfg)
    return await client.ping() and cfg.blender_executable is not None


@pytest.mark.asyncio
async def test_live_end_to_end_workflow(tmp_path: Path):
    if not await _is_live_ready():
        pytest.skip("Verge3D App Manager or Blender is not running/available locally.")

    # 1. Server status, logs, templates, global settings, existing apps
    status = json.loads(await srv.verge3d_server_status())
    assert status["running"] is True
    assert status["blender"]["executable"] is not None

    logs = json.loads(await srv.verge3d_server_logs(tail=20))
    assert logs["line_count"] > 0

    templates = json.loads(await srv.verge3d_list_templates())
    assert "Standard Light" in templates["installed_template_dirs"]

    global_cfg = json.loads(await srv.verge3d_global_settings(action="get"))
    assert "extAppsDirectory" in global_cfg["settings"]

    plugins = json.loads(await srv.verge3d_puzzles_plugins(action="list"))
    plugin_names = [p["name"] for p in plugins["plugins"]]
    assert "E-Commerce" in plugin_names

    builtin_lib = json.loads(await srv.verge3d_puzzles_library(action="list_builtin"))
    assert builtin_lib["count"] > 0

    # 2. Create a temporary test app and exercise full lifecycle
    test_app = f"_v3d_mcp_test_{uuid.uuid4().hex[:6]}"
    try:
        created = json.loads(
            await srv.verge3d_create_app(
                app_name=test_app,
                template_name="Standard Light",
                copy_opentype_module=True,
                copy_physics_module=False,
                copy_ktx2_module=True,
            )
        )
        assert created["created"] is True

        # App info & files
        info = json.loads(await srv.verge3d_get_app_info(test_app))
        assert info["name"] == test_app
        assert "v3d.js" in info["modules_installed"]

        files_list = json.loads(await srv.verge3d_app_files(test_app, action="list"))
        assert files_list["count"] > 5

        # App settings read + update + re-read
        app_settings = json.loads(await srv.verge3d_get_app_settings(test_app))
        assert "title" in app_settings["settings"]

        upd_settings = json.loads(
            await srv.verge3d_update_app_settings(
                test_app,
                {"title": "MCP Automated Title", "description": "Created by verge3d-mcp test"},
            )
        )
        assert upd_settings["saved"] is True

        app_settings_after = json.loads(await srv.verge3d_get_app_settings(test_app))
        assert app_settings_after["settings"]["title"] == "MCP Automated Title"

        # Puzzles save + read + backup verification
        sample_xml = (
            '<xml xmlns="http://www.w3.org/1999/xhtml">'
            '<tab name="init" type="InitTab" active="false"></tab>'
            '<tab name="main" type="MainTab" active="true"></tab>'
            "</xml>"
        )
        saved_puzzles = json.loads(
            await srv.verge3d_puzzles_save(test_app, sample_xml, "/* mcp test logic */\n")
        )
        assert saved_puzzles["saved"] is True

        puzzles_read = json.loads(
            await srv.verge3d_puzzles_read(test_app, include_xml=True, include_js=True)
        )
        assert puzzles_read["summary"]["tab_count"] == 2
        assert len(puzzles_read["backups"]) >= 1

        # 3. Blender inspect, configure, clipping plane, export GLTF/GLB, Sneak Peek
        scene = json.loads(await srv.verge3d_blender_inspect_scene(app_name=test_app))
        assert "v3d_export" in scene
        assert len(scene["cameras"]) >= 1
        first_cam = next(iter(scene["cameras"].keys()))

        cfg_exp = json.loads(
            await srv.verge3d_blender_configure_export(
                app_name=test_app,
                v3d_export={"aa_method": "MSAA4", "lzma_enabled": False},
                outline={"enabled": True, "edge_strength": 4.0},
                save_blend=True,
            )
        )
        assert cfg_exp["saved_blend"] is True

        cfg_cam = json.loads(
            await srv.verge3d_blender_configure_camera(
                camera_name=first_cam,
                settings={"controls": "ORBIT", "orbit_min_distance": 1.5, "orbit_max_distance": 25.0},
                app_name=test_app,
                save_blend=True,
            )
        )
        assert cfg_cam["saved_blend"] is True

        clip = json.loads(
            await srv.verge3d_blender_add_clipping_plane(
                name="TestClipPlane",
                location=[0.0, 0.0, 0.5],
                cross_section=True,
                app_name=test_app,
                save_blend=True,
            )
        )
        assert clip["created"] is True

        # Export GLB & GLTF
        glb_out = tmp_path / f"{test_app}.glb"
        exp_glb = json.loads(
            await srv.verge3d_blender_export(
                export_format="glb", output_path=str(glb_out), app_name=test_app
            )
        )
        assert exp_glb["exported"] is True
        assert glb_out.is_file()

        # Inspect exported GLB
        inspected = json.loads(await srv.verge3d_inspect_gltf(file_path=str(glb_out)))
        assert inspected["file"]["format"] == "glb"
        assert "TestClipPlane" in inspected["clipping_planes"]

        # Sneak Peek
        peek = json.loads(await srv.verge3d_blender_sneak_peek(app_name=test_app, open_browser=False))
        assert peek["exported"] is True
        assert "/player/player.html?load=/sneak_peek/sneak_peek.gltf" in peek["sneak_peek_url"]

        # Single HTML composition from GLB
        single_html = tmp_path / "standalone.html"
        composed = json.loads(
            await srv.verge3d_compose_single_html(
                glb_path=str(glb_out), output_html_path=str(single_html), title="Standalone Test"
            )
        )
        assert composed["created"] is True
        assert single_html.stat().st_size > 100_000

        # Export App ZIP & SCORM package
        zip_out = tmp_path / "exported_app.zip"
        zip_res = json.loads(await srv.verge3d_export_app_zip(test_app, save_to=str(zip_out)))
        assert zip_res["created"] is True
        assert zip_out.is_file()

        scorm_out = tmp_path / "course_scorm.zip"
        scorm_res = json.loads(
            await srv.verge3d_create_scorm_package(test_app, save_to=str(scorm_out))
        )
        assert scorm_res["created"] is True
        assert scorm_out.is_file()

        # Integration snippets
        snippets = json.loads(await srv.verge3d_integration_snippets(app_name=test_app))
        assert "<iframe" in snippets["iframe_html"]
        assert snippets["wordpress_plugin_zip"] is not None
    finally:
        # Clean up temporary app via App Manager (/delete moves to Recycle Bin)
        try:
            await srv.verge3d_delete_app(test_app)
        except Exception:
            pass
