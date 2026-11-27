"""Verge3D MCP Server: Comprehensive toolset, resources, and prompts for AI agents."""

from __future__ import annotations

import functools
import json
import math
from typing import Any, Awaitable, Callable

import httpx

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]

from .app_manager import AppManagerClient, AppManagerError
from .apps import get_app_details, list_local_apps, list_templates, manage_app_files
from .assets import (
    compose_single_html,
    compress_or_decompress_lzma,
    compress_texture_ktx2,
    get_integration_snippets,
    inspect_gltf_asset,
)
from .blender_bridge import (
    BlenderBridgeError,
    blender_add_clipping_plane,
    blender_configure_camera,
    blender_configure_export,
    blender_configure_light,
    blender_configure_material,
    blender_configure_object,
    blender_export_scene,
    blender_inspect_scene,
    blender_scene_maintenance,
    blender_sneak_peek,
    ping_live_bridge,
)
from .config import Verge3DConfig, load_config
from .puzzles import (
    manage_puzzles_library,
    manage_puzzles_plugins,
    read_app_puzzles,
    restore_puzzles_backup,
    save_app_puzzles,
)
from .references import (
    BLENDER_V3D_PROPERTIES_REFERENCE,
    PUZZLES_XML_REFERENCE,
    V3D_JS_API_REFERENCE,
)

mcp = MCPServer(
    "verge3d-mcp",
    instructions=(
        "Comprehensive Verge3D MCP server covering the Verge3D App Manager, "
        "Blender Verge3D add-on (export, Sneak Peek, cameras, materials, lights, shadows, "
        "clipping planes, GTAO, outline, animations, maintenance), Puzzles visual logic & plugins, "
        "glTF/GLB/XZ inspection, LZMA/KTX2 optimization, single-HTML export, PWA, Electron/Cordova "
        "native packaging, SCORM LMS export, Asset Store, and Verge3D Network cloud publishing."
    ),
)


def _ctx() -> tuple[Verge3DConfig, AppManagerClient]:
    cfg = load_config()
    return cfg, AppManagerClient(cfg)


def _json_safe(value: Any) -> Any:
    """Replace non-finite floats (Blender uses inf for unbounded limits) with strings,
    because NaN/Infinity are not valid JSON and break strict client parsers."""
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return value


def _json(data: Any) -> str:
    return json.dumps(_json_safe(data), indent=2, default=str, allow_nan=False)


def _describe_error(exc: BaseException) -> str:
    """Turn any exception into an actionable message for the calling agent."""
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        url = load_config().app_manager_url
        return (
            f"Cannot reach the Verge3D App Manager at {url}. Start it with "
            "verge3d_server_control(action='start') or check VERGE3D_HOST/VERGE3D_PORT."
        )
    if isinstance(exc, httpx.TimeoutException):
        return f"Request to the Verge3D App Manager timed out: {exc!r}"
    if isinstance(exc, httpx.HTTPError):
        return f"HTTP error talking to the Verge3D App Manager: {exc}"
    if isinstance(exc, AppManagerError | BlenderBridgeError):
        return str(exc)
    if isinstance(exc, KeyError):
        return f"Not found: {exc.args[0] if exc.args else exc}"
    return f"{type(exc).__name__}: {exc}"


def tool(*dargs: Any, **dkwargs: Any) -> Callable[[Callable[..., Awaitable[str]]], Any]:
    """Register an MCP tool whose failures are reported to the agent.

    The MCP SDK hides the message of any exception that is not a ToolError
    (the agent only sees 'Error executing tool X'), so every domain error is
    converted into a ToolError carrying a readable explanation.
    """

    def deco(fn: Callable[..., Awaitable[str]]) -> Any:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> str:
            try:
                return await fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001 - deliberately reported to the agent
                raise ToolError(_describe_error(exc)) from exc

        return mcp.tool(*dargs, **dkwargs)(wrapper)

    return deco


# ===========================================================================
# CATEGORY 1: App Manager Server & Global Config
# ===========================================================================


@tool()
async def verge3d_server_status() -> str:
    """Get comprehensive Verge3D environment status: App Manager server health, version, flavor, apps folder, engine path, preview dir, Blender executable, toktx availability, and live Blender bridge status."""
    cfg, client = _ctx()
    status = await client.get_status()
    status["blender"] = {
        "executable": str(cfg.blender_executable) if cfg.blender_executable else None,
        "live_bridge": ping_live_bridge(cfg),
    }
    status["toktx_path"] = str(cfg.get_toktx_path()) if cfg.get_toktx_path() else None
    return _json(status)


@tool()
async def verge3d_server_control(action: str, wait_seconds: float = 10.0) -> str:
    """Start, stop, or restart the local Verge3D App Manager server.

    Args:
        action: One of 'start', 'stop', or 'restart'.
        wait_seconds: Max seconds to wait for /ping after start or restart.
    """
    _, client = _ctx()
    act = action.lower().strip()
    if act == "start":
        return _json(await client.start_server(wait_seconds=wait_seconds))
    if act == "stop":
        return _json(await client.stop_server())
    if act == "restart":
        return _json(await client.restart_server(wait_seconds=wait_seconds))
    raise ValueError("action must be 'start', 'stop', or 'restart'.")


@tool()
async def verge3d_server_logs(tail: int = 100) -> str:
    """Fetch recent log lines from the running Verge3D App Manager server (/log).

    Args:
        tail: Number of most recent log lines to return (0 for all).
    """
    _, client = _ctx()
    lines = await client.get_logs(tail=tail)
    return _json({"line_count": len(lines), "lines": lines})


@tool()
async def verge3d_global_settings(
    action: str = "get",
    updates: dict[str, Any] | None = None,
    restart_after_save: bool = False,
) -> str:
    """Read or update Verge3D App Manager global settings (settings.json / /settings/save).

    Supported keys include: extAppsDirectory, theme ('light'|'dark'), checkForUpdates,
    exportSources, uploadSources, useLinkShortener, externalInterface, cacheMaxAge,
    enablePerformanceMode, simplifiedMobileUI, manualURL, proxyHost, proxyPort,
    proxyUser, proxyPass, appTemplates.

    Args:
        action: 'get' or 'update'.
        updates: Dictionary of global settings fields to update (required for 'update').
        restart_after_save: Whether to restart App Manager after saving settings.
    """
    cfg, client = _ctx()
    act = action.lower().strip()
    if act == "get":
        settings = cfg.read_settings_json()
        # Mask sensitive credentials in output
        safe = dict(settings)
        if safe.get("licenseKey"):
            key = str(safe["licenseKey"])
            safe["licenseKey"] = ("***" + key[-4:]) if len(key) > 8 else "***"
        if safe.get("proxyPass"):
            safe["proxyPass"] = "***"
        return _json({"settings_path": str(cfg.settings_json_path), "settings": safe})
    if act == "update":
        if not updates:
            raise ValueError("updates dictionary is required for action='update'.")
        return _json(await client.save_global_settings(updates, restart=restart_after_save))
    raise ValueError("action must be 'get' or 'update'.")


@tool()
async def verge3d_activate_license(license_key: str) -> str:
    """Activate a Verge3D license key via App Manager (/enterkey).

    Args:
        license_key: Your Verge3D license key string.
    """
    _, client = _ctx()
    return _json(await client.enter_license_key(license_key))


# ===========================================================================
# CATEGORY 2: Application Lifecycle & Files
# ===========================================================================


@tool()
async def verge3d_list_apps() -> str:
    """List all local Verge3D applications with their directories, HTML/glTF/blend/max/maya files, Puzzles status, and App Manager URLs."""
    cfg, client = _ctx()
    local_apps = list_local_apps(cfg)
    server_list: list[dict[str, Any]] = []
    if await client.ping():
        try:
            server_list = await client.list_apps_raw()
        except Exception:
            pass
    return _json(
        {
            "apps_dir": str(cfg.resolve_apps_dir()),
            "count": len(local_apps),
            "apps": local_apps,
            "server_app_list": server_list,
        }
    )


@tool()
async def verge3d_get_app_info(app_name: str) -> str:
    """Inspect a specific Verge3D application in detail: template metadata, installed runtime modules (v3d, ammo, basis_transcoder, opentype), main files, puzzles backups, PWA status, disk size, and preview URLs.

    Args:
        app_name: Folder name of the Verge3D application.
    """
    cfg, _ = _ctx()
    return _json(get_app_details(cfg, app_name))


@tool()
async def verge3d_list_templates() -> str:
    """List available Verge3D application templates (Standard Light, Standard Dark, Blank Scene, Code-Based, plus any custom templates)."""
    cfg, _ = _ctx()
    return _json(list_templates(cfg))


@tool()
async def verge3d_create_app(
    app_name: str,
    template_name: str = "Standard Light",
    display_name: str | None = None,
    copy_opentype_module: bool = True,
    copy_physics_module: bool = False,
    copy_ktx2_module: bool = True,
) -> str:
    """Create a new Verge3D application via App Manager (/create).

    Args:
        app_name: Folder/slug name for the new app (no slashes, e.g. 'my_configurator').
        template_name: Template name ('Standard Light', 'Standard Dark', 'Blank Scene', 'Code-Based', etc.).
        display_name: Human-readable title (defaults to title-cased app_name).
        copy_opentype_module: Copy opentype.js (needed for procedural 3D text).
        copy_physics_module: Copy ammo.wasm.js + ammo.wasm.wasm (Bullet physics engine).
        copy_ktx2_module: Copy basis_transcoder.js + basis_transcoder.wasm (KTX2 compressed textures).
    """
    _, client = _ctx()
    return _json(
        await client.create_app(
            app_name=app_name,
            template_name=template_name,
            display_name=display_name,
            copy_opentype_module=copy_opentype_module,
            copy_physics_module=copy_physics_module,
            copy_ktx2_module=copy_ktx2_module,
        )
    )


@tool()
async def verge3d_delete_app(app_name: str) -> str:
    """Safely delete a Verge3D application by moving its folder to the OS Trash / Recycle Bin via App Manager (/delete).

    Args:
        app_name: Folder name of the application to delete.
    """
    _, client = _ctx()
    return _json(await client.delete_app(app_name))


@tool()
async def verge3d_update_app(
    app_name: str,
    check_only: bool = False,
    modules: list[str] | None = None,
    files: list[str] | None = None,
) -> str:
    """Check for engine/template updates or update a Verge3D application (or all apps when app_name='ALL').

    Args:
        app_name: Application folder name, or 'ALL' to update every outdated application.
        check_only: If True, inspect available updates without modifying files.
        modules: Optional explicit list of engine modules to update (e.g. ['v3d.js', 'basis_transcoder.js']).
        files: Optional explicit list of template files to merge/update (e.g. ['my_app.js', 'media']).
    """
    _, client = _ctx()
    if app_name.upper() == "ALL":
        if check_only:
            cfg = load_config()
            checks = {}
            for app in list_local_apps(cfg):
                checks[app["name"]] = await client.get_update_app_info(app["name"])
            return _json({"check_only": True, "apps": checks})
        return _json(await client.update_all_apps())
    if check_only:
        return _json(await client.get_update_app_info(app_name))
    return _json(await client.update_app(app_name, modules=modules, files=files))


@tool()
async def verge3d_export_app_zip(app_name: str, save_to: str | None = None) -> str:
    """Create a ZIP archive of a Verge3D application via App Manager (/storage/create_app_zip) and optionally download it to a local path.

    Args:
        app_name: Application folder name.
        save_to: Optional absolute local file path where the ZIP should be saved.
    """
    _, client = _ctx()
    return _json(await client.create_app_zip(app_name, save_to=save_to))


@tool()
async def verge3d_import_app_zip(zip_path: str) -> str:
    """Import a Verge3D application ZIP archive into the local applications folder via App Manager (/storage/drop_app_zip).

    Args:
        zip_path: Absolute path to the application .zip file.
    """
    _, client = _ctx()
    return _json(await client.import_app_zip(zip_path))


@tool()
async def verge3d_app_files(
    app_name: str,
    action: str,
    rel_path: str = "",
    content: str | None = None,
) -> str:
    """List, read, write, or delete files inside a Verge3D application folder (HTML, JS, CSS, JSON, etc.) safely sandboxed to that app.

    Args:
        app_name: Application folder name.
        action: One of 'list', 'read', 'write', or 'delete'.
        rel_path: Relative path within the app folder (optional for 'list', required for 'read'/'write'/'delete').
        content: Text content to write (required for 'write').
    """
    cfg, _ = _ctx()
    return _json(manage_app_files(cfg, app_name, action, rel_path=rel_path, content=content))


# ===========================================================================
# CATEGORY 3: App Branding, Preloader, Annotations & PWA Settings
# ===========================================================================


@tool()
async def verge3d_get_app_settings(app_name: str) -> str:
    """Read all parsed Verge3D Application Settings for an app (HTML title/description/favicons, Preloader logo/bar/colors, UI buttons, Annotations colors/font, OpenGraph/Twitter sharing, WebGL error message/image, PWA webAppName & offlinePWA).

    Args:
        app_name: Application folder name.
    """
    _, client = _ctx()
    return _json({"app_name": app_name, "settings": await client.get_app_settings(app_name)})


@tool()
async def verge3d_update_app_settings(app_name: str, settings: dict[str, Any]) -> str:
    """Update Verge3D Application Settings via App Manager (/app_settings/save).

    Supported keys: title, description, favicon48, favicon180, favicon192, favicon512,
    openGraphTitle, openGraphDescription, openGraphImage, twitterCard ('summary'|'summary_large_image'),
    annotationColor, annotationBackColor, annotationBorderColor, annotationFont,
    annotationDialogColor, annotationDialogBackColor, annotationDialogBorderColor,
    preloaderImage, preloaderImageWidth, preloaderImageHeight, preloaderDropShadowColor,
    preloaderDropShadowWidth, preloaderBarHeight, preloaderBarCSSColor, preloaderBarBorderColor,
    preloaderBackColor, fullscreenOpenImage, fullscreenCloseImage, moveForwardImage,
    webglErrorImage, webglErrorMsg, webAppName, offlinePWA (bool or 'true'/'false').

    Args:
        app_name: Application folder name.
        settings: Dictionary of setting keys and values to apply.
    """
    _, client = _ctx()
    return _json(await client.save_app_settings(app_name, settings))


@tool()
async def verge3d_upload_app_image(app_name: str, image_path: str) -> str:
    """Upload an image (PNG, JPEG, WebP, or SVG) into an app's media/ folder via App Manager (/app_settings/save_image). Returns the /applications/<app>/media/<file> URL ready to pass into verge3d_update_app_settings.

    Args:
        app_name: Application folder name.
        image_path: Local path to the image file to upload.
    """
    _, client = _ctx()
    return _json(await client.upload_app_image(app_name, image_path))


@tool()
async def verge3d_update_service_worker(app_name: str) -> str:
    """Regenerate and bump the version of an app's offline PWA Service Worker cache (v3d_pwa_cache.js) via App Manager (/app_settings/update_worker).

    Args:
        app_name: Application folder name.
    """
    _, client = _ctx()
    return _json(await client.update_service_worker(app_name))


# ===========================================================================
# CATEGORY 4: Puzzles Visual Logic, Library & Plugins
# ===========================================================================


@tool()
async def verge3d_puzzles_read(
    app_name: str,
    include_xml: bool = False,
    include_js: bool = False,
) -> str:
    """Read and summarize an app's Puzzles visual logic (tabs, variables, procedures, init settings, block type counts, timestamped backups, plus optional raw visual_logic.xml and visual_logic.js).

    Args:
        app_name: Application folder name.
        include_xml: Include raw visual_logic.xml text.
        include_js: Include raw visual_logic.js text.
    """
    cfg, _ = _ctx()
    return _json(
        read_app_puzzles(cfg, app_name, include_xml=include_xml, include_js=include_js)
    )


@tool()
async def verge3d_puzzles_save(
    app_name: str,
    xml_content: str,
    js_content: str | None = None,
    xml_filename: str = "visual_logic.xml",
    js_filename: str = "visual_logic.js",
) -> str:
    """Validate and save Puzzles XML (visual_logic.xml) via App Manager (/storage/xml), automatically creating a timestamped backup in v3d_app_data/puzzles_backup/.

    IMPORTANT: visual_logic.js is normally compiled by the Puzzles editor from the XML. Leave
    js_content empty to keep the existing visual_logic.js untouched; then open the returned
    puzzles_editor_url and click Save so the editor regenerates matching JS. Only pass
    js_content if you deliberately want to replace the compiled code (it will NOT be checked
    against the XML).

    Args:
        app_name: Application folder name.
        xml_content: Full well-formed Puzzles XML document.
        js_content: Optional replacement visual_logic.js code (omit to keep the current file).
        xml_filename: Target XML filename inside the app folder (default 'visual_logic.xml').
        js_filename: Target JS filename inside the app folder (default 'visual_logic.js').
    """
    cfg, client = _ctx()
    return _json(
        await save_app_puzzles(
            client,
            cfg,
            app_name,
            xml_content=xml_content,
            js_content=js_content,
            xml_filename=xml_filename,
            js_filename=js_filename,
        )
    )


@tool()
async def verge3d_puzzles_restore_backup(app_name: str, backup_filename: str) -> str:
    """Restore a timestamped Puzzles XML backup from v3d_app_data/puzzles_backup/.

    Args:
        app_name: Application folder name.
        backup_filename: Backup filename (from verge3d_puzzles_read backups list).
    """
    cfg, _ = _ctx()
    return _json(restore_puzzles_backup(cfg, app_name, backup_filename))


@tool()
async def verge3d_puzzles_library(
    action: str,
    category_name: str = "",
    category_xml: str = "",
) -> str:
    """Browse built-in Verge3D Puzzles Library snippets or manage reusable user library snippets (my_library.xml).

    Args:
        action: One of 'list_builtin', 'get_builtin', 'list_user', 'get_user', 'add_user', 'delete_user'.
        category_name: Entry name (for get_builtin, get_user, delete_user).
        category_xml: XML <category name="...">...</category> snippet (for add_user).
    """
    cfg, client = _ctx()
    return _json(
        await manage_puzzles_library(
            client,
            cfg,
            action=action,
            category_name=category_name,
            category_xml=category_xml,
        )
    )


@tool()
async def verge3d_puzzles_plugins(
    action: str,
    plugin_name: str = "",
    init_plug_content: str = "",
    blocks: dict[str, str] | None = None,
) -> str:
    """List installed Verge3D Puzzles plugins, read a plugin's init.plug and .block definitions, or scaffold a new custom Puzzles plugin in puzzles/plugins/<plugin_name>/.

    Args:
        action: One of 'list', 'read', or 'create'.
        plugin_name: Plugin folder name (required for 'read' and 'create').
        init_plug_content: Contents of init.plug (required for 'create').
        blocks: Mapping of block_name -> .block file contents (for 'create').
    """
    cfg, client = _ctx()
    return _json(
        await manage_puzzles_plugins(
            client,
            cfg,
            action=action,
            plugin_name=plugin_name,
            init_plug_content=init_plug_content,
            blocks=blocks,
        )
    )


# ===========================================================================
# CATEGORY 5: Blender <-> Verge3D Authoring & Export
# ===========================================================================


@tool()
async def verge3d_blender_inspect_scene(
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
) -> str:
    """Inspect ALL Verge3D properties inside a Blender .blend file (or live Blender session): v3d_export, scene.v3d (GTAO & Outline), world.v3d, collections, cameras, objects, materials, lights, light probes, meshes/curves line rendering, and images.

    Args:
        blend_path: Path to a .blend file (headless Blender CLI mode).
        app_name: Verge3D app name whose .blend file should be inspected (alternative to blend_path).
        use_live_blender: If True, inspect the active open Blender GUI scene via verge3d_mcp_bridge addon.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_inspect_scene(
            cfg, blend_path=blend_path, app_name=app_name, use_live_blender=use_live_blender
        )
    )


@tool()
async def verge3d_blender_export(
    export_format: str = "gltf",
    output_path: str | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    export_settings: dict[str, Any] | None = None,
    save_blend: bool = False,
) -> str:
    """Export a Blender scene to Verge3D .gltf, .glb, or standalone .html using Blender's Verge3D exporter (bpy.ops.export_scene.v3d_gltf / v3d_glb / v3d_html).

    Args:
        export_format: 'gltf', 'glb', or 'html'.
        output_path: Destination file path (defaults to <app_dir>/<app_name>.<fmt> if app_name is provided).
        blend_path: Source .blend file path (headless mode).
        app_name: Verge3D app name (auto-locates .blend and default export destination).
        use_live_blender: Export from the live open Blender GUI scene via verge3d_mcp_bridge.
        export_settings: Optional dict of V3DExportSettings overrides (e.g. lzma_enabled, compress_textures, bake_modifiers, aa_method, shadow_map_type, use_hdr, use_oit, ibl_environment_mode, eevee_use_shadows, copyright, etc.).
        save_blend: Save the .blend file after applying export_settings overrides.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_export_scene(
            cfg,
            export_format=export_format,
            output_path=output_path,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            export_settings=export_settings,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_sneak_peek(
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    open_browser: bool = False,
) -> str:
    """Run Verge3D Sneak Peek: export a Blender scene into App Manager's temporary preview directory and return the live WebGL preview URL (http://localhost:8668/player/player.html?load=/sneak_peek/sneak_peek.gltf).

    Args:
        blend_path: Source .blend file path.
        app_name: Verge3D app name whose .blend should be previewed.
        use_live_blender: Export the currently open Blender scene via verge3d_mcp_bridge.
        open_browser: Open the Sneak Peek URL in the system default browser.
    """
    cfg, client = _ctx()
    return _json(
        await blender_sneak_peek(
            client,
            cfg,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            open_browser=open_browser,
        )
    )


@tool()
async def verge3d_blender_configure_export(
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    v3d_export: dict[str, Any] | None = None,
    gtao: dict[str, Any] | None = None,
    outline: dict[str, Any] | None = None,
    world_dithering: bool | None = None,
    collection_exports: dict[str, bool] | None = None,
    save_blend: bool = True,
) -> str:
    """Configure Verge3D scene-level settings in Blender: V3DExportSettings (AA, HDR, OIT, LZMA, KTX2, shadows, IBL, animation bake), GTAO Ambient Occlusion, Outline post-processing effect, World dithering, and per-Collection export toggles.

    Args:
        blend_path: Source .blend file path.
        app_name: Verge3D app name.
        use_live_blender: Target the live open Blender scene via verge3d_mcp_bridge.
        v3d_export: Properties on scene0.v3d_export (plus 'eevee_use_shadows').
        gtao: Properties on scene.v3d (use_gtao, gtao_distance, gtao_quality, gtao_factor, use_gtao_bent_normals).
        outline: Properties on scene.v3d.outline (enabled, edge_strength, edge_glow, edge_thickness, pulse_period, visible_edge_color, hidden_edge_color, render_hidden_edge).
        world_dithering: Set active world.v3d.dithering.
        collection_exports: Mapping of collection_name -> enable_export bool.
        save_blend: Save the .blend file after modifying.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_configure_export(
            cfg,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            v3d_export=v3d_export,
            gtao=gtao,
            outline=outline,
            world_dithering=world_dithering,
            collection_exports=collection_exports,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_configure_camera(
    camera_name: str,
    settings: dict[str, Any],
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    update_view: bool = True,
    save_blend: bool = True,
) -> str:
    """Configure Verge3D Camera settings in Blender (Orbit/Flying/First-Person/None controls, speed, panning, orbit distance/zoom/polar/azimuth limits, orbit_target or orbit_target_object, FPS collision material/gaze level/story height, pointer lock).

    Args:
        camera_name: Blender Camera object or datablock name (e.g. 'Camera').
        settings: Dict of camera.v3d properties (controls, enable_pan, rotate_speed, move_speed, orbit_min_distance, orbit_max_distance, orbit_min_zoom, orbit_max_zoom, orbit_min_polar_angle, orbit_max_polar_angle, orbit_min_azimuth_angle, orbit_max_azimuth_angle, orbit_target, orbit_target_object, orbit_target_show, fps_collision_material, fps_gaze_level, fps_story_height, enable_pointer_lock).
        blend_path: Source .blend file path.
        app_name: Verge3D app name.
        use_live_blender: Target the live open Blender scene.
        update_view: Re-orient Orbit camera toward its target after updating.
        save_blend: Save the .blend file after modifying.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_configure_camera(
            cfg,
            camera_name=camera_name,
            settings=settings,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            update_view=update_view,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_configure_object(
    object_name: str,
    settings: dict[str, Any] | None = None,
    line_rendering: dict[str, Any] | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> str:
    """Configure Verge3D Object properties (animation auto/loop/repeat/offset, render_order, frustum_culling, use_shadows, hidpi_compositing, fix_ortho_zoom, Fit to Camera Edge canvas_fit_*, Visibility Breakpoints canvas_break_*) and Mesh/Curve Line Rendering settings.

    Args:
        object_name: Blender object name.
        settings: Dict of obj.v3d properties.
        line_rendering: Optional dict of line_rendering_settings (enable, color [r,g,b], width).
        blend_path: Source .blend file path.
        app_name: Verge3D app name.
        use_live_blender: Target live Blender session.
        save_blend: Save the .blend file after modifying.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_configure_object(
            cfg,
            object_name=object_name,
            settings=settings,
            line_rendering=line_rendering,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_configure_material(
    material_name: str | None = None,
    material_settings: dict[str, Any] | None = None,
    image_compression: dict[str, str] | None = None,
    texture_anisotropy: str | None = None,
    noise_settings: dict[str, float] | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> str:
    """Configure Verge3D Material settings (blend_method, transparency_hack, render_side, depth_write, depth_test, dithering, gltf_compat), per-Image KTX2 compression method (AUTO/UASTC/ETC1S/DISABLE), ShaderNodeTexImage anisotropy ('1'|'2'|'4'|'8'|'16'), and ShaderNodeTexNoise settings.

    Args:
        material_name: Blender material name (optional if only configuring image_compression).
        material_settings: Dict of mat.v3d properties.
        image_compression: Mapping of Blender image datablock name -> 'AUTO'|'UASTC'|'ETC1S'|'DISABLE'.
        texture_anisotropy: Anisotropic filtering value applied to image texture nodes in material_name.
        noise_settings: Optional dict with falloff_factor / dispersion_factor for noise nodes in material_name.
        blend_path: Source .blend file path.
        app_name: Verge3D app name.
        use_live_blender: Target live Blender session.
        save_blend: Save the .blend file after modifying.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_configure_material(
            cfg,
            material_name=material_name,
            material_settings=material_settings,
            image_compression=image_compression,
            texture_anisotropy=texture_anisotropy,
            noise_settings=noise_settings,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_configure_light(
    light_name: str | None = None,
    shadow_settings: dict[str, Any] | None = None,
    lightprobe_name: str | None = None,
    lightprobe_settings: dict[str, Any] | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> str:
    """Configure Verge3D Light shadow settings (radius, esm_exponent, buffer_clip_start, buffer_bias, cascade_count, cascade_fade, cascade_max_distance, cascade_exponent, csm_light_margin) and LightProbe settings (use_custom_influence, influence_collection, invert_influence_collection, intensity, falloff).

    Args:
        light_name: Blender Light object or datablock name.
        shadow_settings: Dict of light.data.v3d.shadow properties.
        lightprobe_name: Blender LightProbe object or datablock name.
        lightprobe_settings: Dict of lightprobe.data.v3d properties.
        blend_path: Source .blend file path.
        app_name: Verge3D app name.
        use_live_blender: Target live Blender session.
        save_blend: Save the .blend file after modifying.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_configure_light(
            cfg,
            light_name=light_name,
            shadow_settings=shadow_settings,
            lightprobe_name=lightprobe_name,
            lightprobe_settings=lightprobe_settings,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_add_clipping_plane(
    name: str = "ClippingPlane",
    location: list[float] | None = None,
    rotation_euler: list[float] | None = None,
    affected_collection: str | None = None,
    negated: bool = False,
    clip_shadows: bool = False,
    union_planes: bool = True,
    cross_section: bool = False,
    cross_section_color: list[float] | None = None,
    cross_section_size: float = 100.0,
    cross_section_render_side: str = "FRONT",
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> str:
    """Create or configure a Verge3D Clipping Plane Empty object (with optional filled cross-section).

    Args:
        name: Object name (creates new Empty if not found, updates existing if found).
        location: [x, y, z] world coordinates.
        rotation_euler: [rx, ry, rz] Euler angles in radians.
        affected_collection: Name of Blender Collection affected by this clipping plane.
        negated: Swap clipped and unclipped sides.
        clip_shadows: Clip shadows cast from clipped objects.
        union_planes: Construct a union from all clipping planes instead of intersection.
        cross_section: Fill cross-section between clipping plane and affected objects.
        cross_section_color: [r, g, b, a] cross-section color (0..1).
        cross_section_size: Cross-section plane size.
        cross_section_render_side: 'FRONT', 'BACK', or 'DOUBLE'.
        blend_path: Source .blend file path.
        app_name: Verge3D app name.
        use_live_blender: Target live Blender session.
        save_blend: Save the .blend file after modifying.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_add_clipping_plane(
            cfg,
            name=name,
            location=location,
            rotation_euler=rotation_euler,
            affected_collection=affected_collection,
            negated=negated,
            clip_shadows=clip_shadows,
            union_planes=union_planes,
            cross_section=cross_section,
            cross_section_color=cross_section_color,
            cross_section_size=cross_section_size,
            cross_section_render_side=cross_section_render_side,
            blend_path=blend_path,
            app_name=app_name,
            use_live_blender=use_live_blender,
            save_blend=save_blend,
        )
    )


@tool()
async def verge3d_blender_scene_maintenance(
    apply_fixes: bool = True,
    reexport: bool = False,
    reexport_folder: str | None = None,
    app_name: str | None = None,
    blend_path: str | None = None,
    force_glb: bool = False,
    save_blend: bool = True,
    use_live_blender: bool = False,
) -> str:
    """Apply Verge3D's scene compatibility fixes (same as the add-on's re-export fixes: GGX on Principled BSDF incl. inside node groups, remove legacy 'Disable Shadow' node setups, reset world sun_threshold) and/or batch re-export .blend files.

    Modes:
      - Fixes only (default): target blend_path, app_name's main .blend, or the live scene.
      - Batch re-export: set reexport=True with app_name (all .blend files in the app) or
        pass reexport_folder. Existing .gltf/.glb next to each .blend are overwritten.

    Args:
        apply_fixes: Run Verge3D scene compatibility fixes.
        reexport: Re-export every .blend in app_name (or reexport_folder) after fixing.
        reexport_folder: Folder whose .blend files should all be re-exported (implies reexport).
        app_name: Verge3D app name.
        blend_path: Single .blend file to fix.
        force_glb: Export as .glb instead of .gltf during batch re-export.
        save_blend: Resave modified .blend files.
        use_live_blender: Apply fixes to the active open Blender scene.
    """
    cfg, _ = _ctx()
    return _json(
        await blender_scene_maintenance(
            cfg,
            apply_fixes=apply_fixes,
            reexport=reexport,
            reexport_folder=reexport_folder,
            app_name=app_name,
            blend_path=blend_path,
            force_glb=force_glb,
            save_blend=save_blend,
            use_live_blender=use_live_blender,
        )
    )


# ===========================================================================
# CATEGORY 6: glTF/GLB Scene Analysis & Asset Optimization
# ===========================================================================


@tool()
async def verge3d_inspect_gltf(
    file_path: str | None = None,
    app_name: str | None = None,
) -> str:
    """Inspect an exported Verge3D .gltf, .glb, .gltf.xz, or .glb.xz scene file. Lists exact object/mesh/material/camera/light/animation/clipping-plane/light-probe names, Verge3D S8S_* extensions, texture compression status, and buffer sizes.

    Args:
        file_path: Path to .gltf, .glb, .gltf.xz, or .glb.xz file.
        app_name: Verge3D app name (inspects its primary exported glTF/GLB).
    """
    cfg, _ = _ctx()
    return _json(inspect_gltf_asset(cfg, file_path=file_path, app_name=app_name))


@tool()
async def verge3d_compress_lzma(
    input_path: str,
    output_path: str | None = None,
    decompress: bool = False,
) -> str:
    """Compress a Verge3D .gltf, .bin, or .glb file into LZMA (.xz) format for use with Verge3D's useCompAssets / LOAD_COMP_ASSETS mode, or decompress an existing .xz file.

    Args:
        input_path: Path to source file.
        output_path: Optional output path (defaults to <input_path>.xz or strips .xz when decompressing).
        decompress: Set True to decompress an .xz file instead of compressing.
    """
    return _json(
        compress_or_decompress_lzma(
            input_path=input_path, output_path=output_path, decompress=decompress
        )
    )


@tool()
async def verge3d_compress_ktx2(
    input_path: str,
    output_path: str | None = None,
    method: str = "UASTC",
    generate_mipmaps: bool = True,
) -> str:
    """Compress a PNG or JPEG texture into GPU-ready KTX2 format using Verge3D's bundled toktx encoder.

    Args:
        input_path: Path to input PNG/JPEG texture.
        output_path: Optional destination .ktx2 path (defaults to same path with .ktx2 extension).
        method: 'UASTC' (higher quality, Zstandard supercompressed) or 'ETC1S' (smaller file size).
        generate_mipmaps: Generate mipmap chain (recommended True).
    """
    cfg, _ = _ctx()
    return _json(
        compress_texture_ktx2(
            cfg,
            input_path=input_path,
            output_path=output_path,
            method=method,
            generate_mipmaps=generate_mipmaps,
        )
    )


@tool()
async def verge3d_compose_single_html(
    glb_path: str,
    output_html_path: str,
    title: str = "Verge3D Interactive Scene",
) -> str:
    """Bundle any .glb 3D scene and the Verge3D engine runtime (v3d.js) into a completely self-contained single-file .html viewer.

    Args:
        glb_path: Path to source .glb binary glTF file.
        output_html_path: Destination .html file path.
        title: HTML document title.
    """
    cfg, client = _ctx()
    engine_path = None
    if await client.ping():
        try:
            engine_path = await client.get_engine_path()
        except Exception:
            pass
    return _json(
        compose_single_html(
            cfg,
            glb_path=glb_path,
            output_html_path=output_html_path,
            title=title,
            engine_path=engine_path,
        )
    )


# ===========================================================================
# CATEGORY 7: Native Apps, SCORM, E-Commerce/Embeds, Asset Store & Network
# ===========================================================================


@tool()
async def verge3d_create_native_app(
    app_name: str,
    template_name: str = "electron",
    target_platform: str = "win32-x64",
    display_name: str | None = None,
    app_id: str | None = None,
    app_version: str = "0.1.0",
    app_description: str = "Verge3D Application",
    author_name: str = "Developer",
    author_email: str = "author@example.com",
    author_website: str = "https://www.example.com",
    show_fullscreen: bool = False,
    save_to: str | None = None,
) -> str:
    """Package a Verge3D app as a native Desktop (Electron) or Mobile (Cordova) application ZIP via App Manager (/create_native_app/do).

    Args:
        app_name: Verge3D app folder name.
        template_name: 'electron' (desktop) or 'cordova' (mobile iOS/Android).
        target_platform: For Electron: 'win32-x64', 'win32-arm64', 'win32-ia32', 'linux-x64', 'darwin-x64', 'darwin-arm64', or 'none' (source template only). Ignored for Cordova.
        display_name: Application display name.
        app_id: Reverse-domain bundle ID (e.g. 'com.example.myapp').
        app_version: SemVer string (e.g. '1.0.0').
        app_description: Short app description.
        author_name: Author or company name.
        author_email: Author email (Cordova).
        author_website: Author website URL (Cordova).
        show_fullscreen: Launch fullscreen (Electron/Cordova).
        save_to: Optional absolute local path to download and save the generated ZIP.
    """
    _, client = _ctx()
    title = display_name or app_name.replace("_", " ").title()
    bundle_id = app_id or f"com.example.{app_name.replace('_', '').replace('-', '')}"
    return _json(
        await client.create_native_app(
            app_name=app_name,
            template_name=template_name,
            target_platform=target_platform,
            display_name=title,
            app_id=bundle_id,
            app_version=app_version,
            app_description=app_description,
            author_name=author_name,
            author_email=author_email,
            author_website=author_website,
            show_fullscreen=show_fullscreen,
            save_to=save_to,
        )
    )


@tool()
async def verge3d_create_scorm_package(
    app_name: str,
    course_name: str | None = None,
    course_id: str | None = None,
    default_item_title: str = "Run App",
    save_to: str | None = None,
) -> str:
    """Package a Verge3D application as a SCORM 1.2 LMS e-learning ZIP package via App Manager (/create_scorm/do).

    Args:
        app_name: Verge3D app folder name.
        course_name: LMS course display title.
        course_id: Reverse-domain course identifier (e.g. 'com.example.course').
        default_item_title: Title of the default SCORM launch item.
        save_to: Optional absolute local path to save the generated SCORM ZIP.
    """
    _, client = _ctx()
    title = course_name or app_name.replace("_", " ").title()
    cid = course_id or f"com.example.{app_name.replace('_', '').replace('-', '')}"
    return _json(
        await client.create_scorm_package(
            app_name=app_name,
            course_name=title,
            course_id=cid,
            default_item_title=default_item_title,
            save_to=save_to,
        )
    )


@tool()
async def verge3d_network(
    action: str,
    app_name: str | None = None,
    as_zip: bool = False,
    keys: list[str] | None = None,
) -> str:
    """Interact with Verge3D Network cloud CDN hosting (/network/*).

    Args:
        action: One of 'status' (list cloud files), 'upload' (publish app to CDN), 'download' (download keys to local apps dir), 'delete' (delete cloud keys), 'progress', or 'cancel'.
        app_name: Verge3D app name (required for 'upload').
        as_zip: If True during 'upload', upload as a single ZIP archive instead of live web files.
        keys: Full S3 object keys exactly as returned in 'status' -> keys (required for 'delete' or 'download').
    """
    _, client = _ctx()
    return _json(
        await client.network_request(
            action=action, app_name=app_name, as_zip=as_zip, keys=keys
        )
    )


@tool()
async def verge3d_asset_store(
    action: str = "list",
    query: str = "",
    category: str = "",
    download_url: str = "",
    demo_url: str = "",
) -> str:
    """Browse/search official Verge3D Asset Store items for this Verge3D flavor, or download & install a free demo into the local applications folder.

    Args:
        action: 'list' or 'download'.
        query: Search substring for 'list' (matches title/description).
        category: Optional filter for 'list' on item type (e.g. 'demo', 'library').
        download_url: The 'download_url' of an item from 'list' whose downloadable=true (required for 'download').
        demo_url: Deprecated alias of download_url.
    """
    _, client = _ctx()
    act = action.lower().strip()
    if act == "list":
        return _json(await client.asset_store_list(query=query, category=category))
    if act == "download":
        url = download_url or demo_url
        if not url:
            raise ValueError("download_url is required for action='download'.")
        return _json(await client.asset_store_download(url))
    raise ValueError("action must be 'list' or 'download'.")


@tool()
async def verge3d_integration_snippets(
    app_name: str | None = None,
    embed_url: str | None = None,
    width: str = "100%",
    height: str = "600px",
) -> str:
    """Generate ready-to-use iframe embed HTML, ExternalInterface JS bridge boilerplate, and locate Verge3D's bundled WordPress plugin (verge3d.zip) and Shopify Liquid templates.

    Args:
        app_name: Optional local Verge3D app name.
        embed_url: Optional custom/published URL to embed (overrides local app URL).
        width: iframe width attribute.
        height: iframe height attribute.
    """
    cfg, _ = _ctx()
    return _json(
        get_integration_snippets(
            cfg, app_name=app_name, embed_url=embed_url, width=width, height=height
        )
    )


# ===========================================================================
# MCP RESOURCES
# ===========================================================================


@mcp.resource("verge3d://status")
async def resource_status() -> str:
    """Live Verge3D App Manager and Blender environment status."""
    return await verge3d_server_status()


@mcp.resource("verge3d://apps")
async def resource_apps() -> str:
    """List of all local Verge3D applications."""
    return await verge3d_list_apps()


@mcp.resource("verge3d://apps/{app_name}")
async def resource_app_detail(app_name: str) -> str:
    """Detailed metadata for a specific Verge3D application."""
    return await verge3d_get_app_info(app_name)


@mcp.resource("verge3d://reference/v3d-js-api")
def resource_v3d_js_api() -> str:
    """Quick reference for Verge3D's v3d.js runtime API and ExternalInterface."""
    return V3D_JS_API_REFERENCE


@mcp.resource("verge3d://reference/blender-properties")
def resource_blender_properties() -> str:
    """Complete reference of all Verge3D Blender add-on properties."""
    return BLENDER_V3D_PROPERTIES_REFERENCE


@mcp.resource("verge3d://reference/puzzles-xml")
def resource_puzzles_xml() -> str:
    """Reference for Verge3D Puzzles XML structure and custom plugin format."""
    return PUZZLES_XML_REFERENCE


# ===========================================================================
# MCP PROMPTS
# ===========================================================================


@mcp.prompt()
def create_interactive_configurator(
    app_name: str,
    product_description: str = "3D product configurator",
) -> str:
    """Step-by-step workflow prompt to create and configure a Verge3D 3D product configurator."""
    return (
        f"Build an interactive Verge3D web application named '{app_name}' ({product_description}).\n\n"
        "Follow these steps using the Verge3D MCP tools:\n"
        "1. Verify server health with `verge3d_server_status` (start App Manager if needed).\n"
        "2. Create the app using `verge3d_create_app` (enable KTX2 and OpenType modules as needed).\n"
        "3. Inspect the app's `.blend` file with `verge3d_blender_inspect_scene` and configure camera orbit limits "
        "(`verge3d_blender_configure_camera`), lighting/shadows (`verge3d_blender_configure_light`), "
        "materials (`verge3d_blender_configure_material`), and export settings (`verge3d_blender_configure_export`).\n"
        "4. Export the scene via `verge3d_blender_export` and verify object/material/animation names with `verge3d_inspect_gltf`.\n"
        "5. Add interactivity via `<app_name>.js` (`verge3d_app_files`) or Puzzles (`verge3d_puzzles_save`).\n"
        "6. Configure branding, preloader, SEO, and PWA offline support with `verge3d_update_app_settings`.\n"
        "7. Preview with `verge3d_blender_sneak_peek` or the app's local App Manager URL."
    )


@mcp.prompt()
def optimize_verge3d_scene(app_name: str) -> str:
    """Audit and optimize a Verge3D application for fast web loading and smooth WebGL FPS."""
    return (
        f"Audit and optimize the Verge3D application '{app_name}' for web performance:\n\n"
        "1. Call `verge3d_get_app_info` and `verge3d_inspect_gltf` to measure asset sizes, texture formats, "
        "node/mesh/material counts, and whether LZMA (`.xz`) and KTX2 (`.ktx2`) compression are active.\n"
        "2. Call `verge3d_blender_inspect_scene` to check `aa_method`, `shadow_map_type`, `shadow_cube_size`, "
        "`shadow_cascade_size`, `ibl_environment_mode`, `optimize_attrs`, `lzma_enabled`, `compress_textures`, "
        "and per-object `frustum_culling`.\n"
        "3. Apply optimizations via `verge3d_blender_configure_export`, `verge3d_compress_ktx2`, and `verge3d_compress_lzma`, "
        "ensure `LOAD_COMP_ASSETS` matches LZMA status in Puzzles (`verge3d_puzzles_read`), and re-export.\n"
        "4. Report before/after file sizes and remaining recommendations."
    )


@mcp.prompt()
def package_and_deploy(app_name: str, target: str = "web") -> str:
    """Guide for packaging and deploying a Verge3D application to Web/PWA, Desktop, Mobile, SCORM, or CDN."""
    return (
        f"Prepare and package Verge3D app '{app_name}' for deployment target '{target}':\n\n"
        "1. Inspect the app via `verge3d_get_app_info` and check if engine modules need updating via "
        "`verge3d_update_app(check_only=True)`.\n"
        "2. Verify SEO/OpenGraph/favicon/PWA settings with `verge3d_get_app_settings`.\n"
        "3. Based on target:\n"
        "   - Web/PWA: enable `offlinePWA` and call `verge3d_update_service_worker`, or export ZIP with `verge3d_export_app_zip`.\n"
        "   - Standalone single HTML: export `.glb` and bundle with `verge3d_compose_single_html`.\n"
        "   - Desktop (Electron) / Mobile (Cordova): call `verge3d_create_native_app`.\n"
        "   - LMS e-learning: call `verge3d_create_scorm_package`.\n"
        "   - WordPress / Shopify / iframe: call `verge3d_integration_snippets`.\n"
        "   - Verge3D Network CDN: call `verge3d_network(action='upload', app_name=...)`."
    )
