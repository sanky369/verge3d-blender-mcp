"""Blender <-> Verge3D automation via headless Blender CLI and optional live TCP bridge."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import tempfile
import textwrap
import webbrowser
from pathlib import Path
from typing import Any

from .app_manager import AppManagerClient
from .apps import resolve_app_dir
from .config import Verge3DConfig

RESULT_BEGIN = "__V3D_MCP_RESULT_BEGIN__"
RESULT_END = "__V3D_MCP_RESULT_END__"


def _py(val: Any) -> str:
    """Safely serialize any JSON-compatible value into a valid Python expression."""
    return f"json.loads({repr(json.dumps(val))})"


class BlenderBridgeError(RuntimeError):
    """Raised when Blender execution or the live bridge fails."""


# Validation errors raised deliberately by our payloads: the message alone is enough.
_EXPECTED_ERROR_TYPES = {"ValueError", "KeyError", "FileNotFoundError", "TypeError"}


def _format_blender_error(resp: dict[str, Any]) -> str:
    err = str(resp.get("error") or "Unknown Blender error.")
    tb = str(resp.get("traceback") or "").strip()
    if not tb or resp.get("error_type") in _EXPECTED_ERROR_TYPES:
        return err
    # Keep only the innermost frames; full tracebacks are mostly noise for agents.
    return f"{err}\n" + "\n".join(tb.splitlines()[-6:])


def _resolve_blend_path(
    config: Verge3DConfig,
    blend_path: str | None = None,
    app_name: str | None = None,
) -> Path | None:
    if blend_path:
        p = Path(blend_path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f".blend file not found: {p}")
        return p
    if app_name:
        app_dir = resolve_app_dir(config, app_name)
        exact = app_dir / f"{app_name}.blend"
        if exact.is_file():
            return exact
        blends = sorted(app_dir.rglob("*.blend"))
        if blends:
            return blends[0]
        raise FileNotFoundError(f"No .blend file found in Verge3D app '{app_name}'.")
    return None


def _ensure_verge3d_preamble(config: Verge3DConfig) -> str:
    root_str = str(config.verge3d_root) if config.verge3d_root else ""
    return textwrap.dedent(
        f"""\
        import bpy, json, math, os, sys, traceback

        def _is_v3d_module_name(name):
            # 'verge3d' (legacy add-on) or 'bl_ext.<repo>.verge3d' (Blender 4.2+ extension);
            # must not match unrelated add-ons such as 'verge3d_mcp_bridge'.
            return name == 'verge3d' or name.endswith('.verge3d')

        def _v3d_submodule(sub):
            for name, mod in list(sys.modules.items()):
                if name.endswith('.' + sub) and _is_v3d_module_name(name[:-(len(sub) + 1)]):
                    return mod
            return None

        def _ensure_v3d():
            if hasattr(bpy.ops.export_scene, 'v3d_gltf') and hasattr(bpy.context.scene, 'v3d_export'):
                return
            import addon_utils
            for mod in addon_utils.modules():
                if _is_v3d_module_name(mod.__name__):
                    try:
                        bpy.ops.preferences.addon_enable(module=mod.__name__)
                    except Exception:
                        pass
            if hasattr(bpy.ops.export_scene, 'v3d_gltf'):
                return
            v3d_root = {json.dumps(root_str)}
            if v3d_root:
                addons_dir = os.path.join(v3d_root, 'addons')
                if addons_dir not in sys.path:
                    sys.path.insert(0, addons_dir)
                import verge3d
                try:
                    verge3d.register()
                except Exception:
                    pass
            if not hasattr(bpy.ops.export_scene, 'v3d_gltf'):
                raise RuntimeError('Verge3D Blender add-on is not installed or could not be loaded.')

        _ensure_v3d()
        """
    )


def ping_live_bridge(config: Verge3DConfig, timeout: float = 1.0) -> dict[str, Any]:
    """Check if the optional Verge3D MCP Blender Bridge add-on is listening."""
    try:
        with socket.create_connection(
            (config.blender_bridge_host, config.blender_bridge_port), timeout=timeout
        ) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps({"action": "ping"}) + "\n").encode("utf-8"))
            data = _recv_line(sock)
            resp = json.loads(data)
            if not isinstance(resp, dict) or resp.get("bridge") != "verge3d_mcp_bridge":
                raise ValueError("unexpected response")
            return {"connected": True, **resp}
    except OSError:
        return {
            "connected": False,
            "endpoint": f"{config.blender_bridge_host}:{config.blender_bridge_port}",
        }
    except ValueError:
        return {
            "connected": False,
            "endpoint": f"{config.blender_bridge_host}:{config.blender_bridge_port}",
            "error": "Another service is listening on this port (not the Verge3D MCP bridge).",
        }


def _guard_open_in_live_blender(config: Verge3DConfig, blend: Path | None, will_save: bool) -> None:
    """Refuse a headless save of a .blend that is currently open in the live Blender GUI.

    Otherwise the background process overwrites the file underneath the user and their
    next save in the GUI silently reverts (or conflicts with) the change.
    """
    if not (blend and will_save):
        return
    info = ping_live_bridge(config, timeout=0.5)
    open_path = info.get("filepath") if info.get("connected") else None
    if not open_path:
        return
    try:
        same = Path(open_path).resolve() == blend.resolve()
    except OSError:
        same = False
    if same:
        raise BlenderBridgeError(
            f"'{blend}' is open in the live Blender session. Use use_live_blender=True to edit it "
            "there (then save from Blender), or pass save_blend=False for a non-persistent run."
        )


def _recv_line(sock: socket.socket) -> str:
    chunks: list[bytes] = []
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        chunks.append(chunk)
        if b"\n" in chunk:
            break
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def _run_in_live_bridge(config: Verge3DConfig, payload_code: str, timeout: float = 120.0) -> dict[str, Any]:
    """Send Python code to the running Verge3D MCP Blender Bridge add-on."""
    full_code = _ensure_verge3d_preamble(config) + "\n" + payload_code
    try:
        with socket.create_connection(
            (config.blender_bridge_host, config.blender_bridge_port), timeout=5.0
        ) as sock:
            sock.settimeout(timeout + 5.0)
            req = json.dumps({"action": "execute", "code": full_code, "timeout": timeout}) + "\n"
            sock.sendall(req.encode("utf-8"))
            raw = _recv_line(sock)
    except OSError as exc:
        raise BlenderBridgeError(
            f"Could not connect to live Blender bridge at "
            f"{config.blender_bridge_host}:{config.blender_bridge_port}. "
            f"Install & enable blender_addon/verge3d_mcp_bridge.py in Blender, "
            f"or pass blend_path / app_name with use_live_blender=False to use headless Blender CLI. ({exc})"
        ) from exc

    if not raw:
        raise BlenderBridgeError("Live Blender bridge returned empty response.")
    resp = json.loads(raw)
    if not resp.get("ok"):
        raise BlenderBridgeError(_format_blender_error(resp))
    return resp.get("result", {})


async def _run_in_headless_blender(
    config: Verge3DConfig,
    payload_code: str,
    blend_path: Path | None = None,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Execute a Verge3D Blender Python payload via headless `blender --background`."""
    if not config.blender_executable or not config.blender_executable.is_file():
        raise BlenderBridgeError(
            "Blender executable not found. Set BLENDER_EXECUTABLE environment variable."
        )

    wrapper = (
        _ensure_verge3d_preamble(config)
        + "\n"
        + textwrap.dedent(
            f"""\
            try:
                _res = None
            """
        )
        + textwrap.indent(payload_code, "    ")
        + textwrap.dedent(
            f"""
                print({json.dumps(RESULT_BEGIN)})
                print(json.dumps({{"ok": True, "result": _res}}, default=str))
                print({json.dumps(RESULT_END)})
            except Exception as _exc:
                print({json.dumps(RESULT_BEGIN)})
                print(json.dumps({{"ok": False, "error": str(_exc), "error_type": type(_exc).__name__, "traceback": traceback.format_exc()}}))
                print({json.dumps(RESULT_END)})
            """
        )
    )

    tmp_script = tempfile.NamedTemporaryFile(
        mode="w", suffix="_v3d_mcp.py", encoding="utf-8", delete=False
    )
    try:
        tmp_script.write(wrapper)
        tmp_script.close()

        cmd = [str(config.blender_executable), "--background"]
        if blend_path:
            cmd.append(str(blend_path))
        cmd.extend(["--python", tmp_script.name])

        def _exec() -> subprocess.CompletedProcess[str]:
            kwargs: dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "timeout": timeout,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if platform.system() == "Windows":
                si = subprocess.STARTUPINFO()
                si.dwFlags = subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = subprocess.SW_HIDE
                kwargs["startupinfo"] = si
            return subprocess.run(cmd, **kwargs)

        proc = await asyncio.to_thread(_exec)
        stdout = proc.stdout or ""
        if RESULT_BEGIN in stdout and RESULT_END in stdout:
            chunk = stdout.split(RESULT_BEGIN, 1)[1].split(RESULT_END, 1)[0].strip()
            parsed = json.loads(chunk)
            if not parsed.get("ok"):
                raise BlenderBridgeError(_format_blender_error(parsed))
            return parsed.get("result", {})

        raise BlenderBridgeError(
            f"Blender exited with code {proc.returncode} without returning structured output.\n"
            f"STDERR: {(proc.stderr or '')[-2000:]}\nSTDOUT: {stdout[-2000:]}"
        )
    finally:
        try:
            os.unlink(tmp_script.name)
        except OSError:
            pass


async def run_blender_payload(
    config: Verge3DConfig,
    payload_code: str,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    timeout: float = 300.0,
    save_blend: bool = False,
) -> dict[str, Any]:
    """Dispatch payload to either live Blender bridge or headless Blender CLI."""
    if use_live_blender:
        return await asyncio.to_thread(_run_in_live_bridge, config, payload_code, timeout)
    resolved = _resolve_blend_path(config, blend_path=blend_path, app_name=app_name)
    if resolved is None:
        raise ValueError(
            "Specify blend_path or app_name for headless Blender, or set use_live_blender=True."
        )
    await asyncio.to_thread(_guard_open_in_live_blender, config, resolved, save_blend)
    return await _run_in_headless_blender(config, payload_code, blend_path=resolved, timeout=timeout)


# ---------------------------------------------------------------------------
# High-level Verge3D Blender Operations
# ---------------------------------------------------------------------------


async def blender_inspect_scene(
    config: Verge3DConfig,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
) -> dict[str, Any]:
    code = textwrap.dedent(
        """\
        def _props_dict(pg, skip=()):
            out = {}
            for prop in pg.bl_rna.properties:
                k = prop.identifier
                if k == 'rna_type' or k in skip:
                    continue
                val = getattr(pg, k)
                if hasattr(val, 'name') and isinstance(val, bpy.types.ID):
                    out[k] = val.name
                elif prop.type == 'POINTER':
                    out[k] = val.name if (val is not None and hasattr(val, 'name')) else None
                elif hasattr(val, '__len__') and not isinstance(val, (str, bytes)):
                    out[k] = list(val)
                else:
                    out[k] = val
            return out

        scene0 = bpy.data.scenes[0]
        scene = bpy.context.scene
        v3d_export = _props_dict(scene0.v3d_export, skip=('collections_exported_idx',))
        v3d_export['eevee_use_shadows'] = getattr(scene0.eevee, 'use_shadows', True)

        scene_v3d = _props_dict(scene.v3d, skip=('outline',))
        scene_v3d['outline'] = _props_dict(scene.v3d.outline)

        worlds = {w.name: _props_dict(w.v3d) for w in bpy.data.worlds}
        collections = {c.name: {'enable_export': c.v3d.enable_export} for c in bpy.data.collections}

        cameras = {}
        for cam in bpy.data.cameras:
            cameras[cam.name] = {
                'type': cam.type,
                'lens': cam.lens,
                'clip_start': cam.clip_start,
                'clip_end': cam.clip_end,
                'v3d': _props_dict(cam.v3d),
            }

        objects = {}
        for obj in bpy.data.objects:
            entry = {
                'type': obj.type,
                'location': [round(v, 4) for v in obj.location],
                'v3d': _props_dict(obj.v3d),
            }
            if obj.type in ('MESH', 'CURVE') and obj.data and hasattr(obj.data, 'v3d'):
                entry['line_rendering'] = _props_dict(obj.data.v3d.line_rendering_settings)
            objects[obj.name] = entry

        materials = {m.name: _props_dict(m.v3d) for m in bpy.data.materials}
        lights = {
            lt.name: {'type': lt.type, 'energy': lt.energy, 'v3d_shadow': _props_dict(lt.v3d.shadow)}
            for lt in bpy.data.lights
        }
        light_probes = {
            lp.name: {'type': lp.type, 'v3d': _props_dict(lp.v3d)}
            for lp in bpy.data.lightprobes
        }
        images = {
            img.name: {'filepath': img.filepath, 'size': list(img.size), 'v3d': _props_dict(img.v3d)}
            for img in bpy.data.images
        }

        _res = {
            'blender_version': '.'.join(str(x) for x in bpy.app.version),
            'blend_filepath': bpy.data.filepath,
            'active_scene': scene.name,
            'render_engine': scene.render.engine,
            'v3d_export': v3d_export,
            'scene_v3d': scene_v3d,
            'worlds': worlds,
            'collections': collections,
            'cameras': cameras,
            'objects': objects,
            'materials': materials,
            'lights': lights,
            'light_probes': light_probes,
            'images': images,
        }
        """
    )
    return await run_blender_payload(
        config, code, blend_path=blend_path, app_name=app_name, use_live_blender=use_live_blender
    )


async def blender_export_scene(
    config: Verge3DConfig,
    export_format: str = "gltf",
    output_path: str | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    export_settings: dict[str, Any] | None = None,
    save_blend: bool = False,
) -> dict[str, Any]:
    fmt = export_format.lower().lstrip(".")
    if fmt not in {"gltf", "glb", "html"}:
        raise ValueError("export_format must be 'gltf', 'glb', or 'html'.")

    resolved_blend = (
        None if use_live_blender else _resolve_blend_path(config, blend_path=blend_path, app_name=app_name)
    )
    if output_path:
        out_file = Path(output_path).expanduser().resolve()
    elif app_name:
        app_dir = resolve_app_dir(config, app_name)
        out_file = app_dir / f"{app_name}.{fmt}"
    elif resolved_blend:
        out_file = resolved_blend.with_suffix(f".{fmt}")
    else:
        raise ValueError("Specify output_path, app_name, or blend_path.")

    out_file.parent.mkdir(parents=True, exist_ok=True)
    op_name = {"gltf": "v3d_gltf", "glb": "v3d_glb", "html": "v3d_html"}[fmt]

    code = textwrap.dedent(
        f"""\
        scene0 = bpy.data.scenes[0]
        v3d_exp = scene0.v3d_export
        overrides = {_py(export_settings or {})}
        applied = {{}}
        for k, v in overrides.items():
            if k == 'eevee_use_shadows':
                scene0.eevee.use_shadows = bool(v)
                applied[k] = bool(v)
            elif hasattr(v3d_exp, k):
                setattr(v3d_exp, k, v)
                applied[k] = v
            else:
                raise ValueError(f"Unknown v3d_export property: {{k}}")

        import time as _time
        out_path = {_py(str(out_file))}
        _t0 = _time.time() - 2.0
        ret = getattr(bpy.ops.export_scene, {_py(op_name)})(filepath=out_path)

        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()

        candidates = [out_path, out_path + '.xz']
        if {_py(fmt)} == 'gltf':
            # Only .gltf exports write a separate binary buffer.
            candidates += [os.path.splitext(out_path)[0] + '.bin', os.path.splitext(out_path)[0] + '.bin.xz']
        out_files = []
        stale_files = []
        for candidate in candidates:
            if os.path.isfile(candidate):
                entry = {{'path': candidate, 'size_bytes': os.path.getsize(candidate)}}
                # Files not touched by this export are leftovers from earlier exports.
                (out_files if os.path.getmtime(candidate) >= _t0 else stale_files).append(entry)

        _res = {{
            'exported': 'FINISHED' in ret,
            'operator': 'export_scene.' + {_py(op_name)},
            'format': {_py(fmt)},
            'output_path': out_path,
            'output_files': out_files,
            'stale_files_not_updated': stale_files,
            'applied_overrides': applied,
            'saved_blend': {_py(save_blend)} and bool(bpy.data.filepath),
        }}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


async def blender_sneak_peek(
    client: AppManagerClient,
    config: Verge3DConfig,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    open_browser: bool = False,
) -> dict[str, Any]:
    if not await client.ping():
        await client.start_server()
    preview_dir = (await client.get_preview_dir()).resolve()
    # Safety: only ever wipe App Manager's own temporary preview folder
    # (tempfile.mkdtemp(prefix='verge3d_tmp_')/preview), never an arbitrary path.
    if preview_dir.name != "preview" or not preview_dir.parent.name.startswith("verge3d_tmp_"):
        raise BlenderBridgeError(
            f"Refusing to clean unexpected Sneak Peek preview directory: {preview_dir}"
        )
    shutil.rmtree(preview_dir, ignore_errors=True)
    preview_dir.mkdir(parents=True, exist_ok=True)

    target = preview_dir / "sneak_peek.gltf"
    code = textwrap.dedent(
        f"""\
        out_path = {json.dumps(str(target))}
        ret = bpy.ops.export_scene.v3d_gltf(filepath=out_path, export_sneak_peek=True)
        _res = {{
            'exported': 'FINISHED' in ret,
            'preview_file': out_path,
            'size_bytes': os.path.getsize(out_path) if os.path.isfile(out_path) else 0,
        }}
        """
    )
    res = await run_blender_payload(
        config, code, blend_path=blend_path, app_name=app_name, use_live_blender=use_live_blender
    )
    url = f"{config.app_manager_url}/player/player.html?load=/sneak_peek/sneak_peek.gltf"
    res["sneak_peek_url"] = url
    if open_browser:
        webbrowser.open(url)
        res["browser_opened"] = True
    return res


async def blender_configure_export(
    config: Verge3DConfig,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    v3d_export: dict[str, Any] | None = None,
    gtao: dict[str, Any] | None = None,
    outline: dict[str, Any] | None = None,
    world_dithering: bool | None = None,
    collection_exports: dict[str, bool] | None = None,
    save_blend: bool = True,
) -> dict[str, Any]:
    code = textwrap.dedent(
        f"""\
        scene0 = bpy.data.scenes[0]
        scene = bpy.context.scene
        updated = {{'v3d_export': {{}}, 'gtao': {{}}, 'outline': {{}}, 'world': {{}}, 'collections': {{}}}}

        for k, v in ({_py(v3d_export or {})}).items():
            if k == 'eevee_use_shadows':
                scene0.eevee.use_shadows = bool(v)
                updated['v3d_export'][k] = bool(v)
            elif hasattr(scene0.v3d_export, k):
                setattr(scene0.v3d_export, k, v)
                updated['v3d_export'][k] = v
            else:
                raise ValueError(f"Unknown v3d_export property: {{k}}")

        for k, v in ({_py(gtao or {})}).items():
            if hasattr(scene.v3d, k):
                setattr(scene.v3d, k, v)
                updated['gtao'][k] = v
            else:
                raise ValueError(f"Unknown scene.v3d property: {{k}}")

        for k, v in ({_py(outline or {})}).items():
            if hasattr(scene.v3d.outline, k):
                setattr(scene.v3d.outline, k, v)
                updated['outline'][k] = v
            else:
                raise ValueError(f"Unknown scene.v3d.outline property: {{k}}")

        wd = {_py(world_dithering)}
        if wd is not None and scene.world:
            scene.world.v3d.dithering = bool(wd)
            updated['world'][scene.world.name] = {{'dithering': bool(wd)}}

        for cname, enabled in ({_py(collection_exports or {})}).items():
            col = bpy.data.collections.get(cname)
            if not col:
                raise ValueError(f"Collection not found: {{cname}}")
            col.v3d.enable_export = bool(enabled)
            updated['collections'][cname] = bool(enabled)

        saved = False
        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True

        _res = {{'updated': updated, 'saved_blend': saved}}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


async def blender_configure_camera(
    config: Verge3DConfig,
    camera_name: str,
    settings: dict[str, Any],
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    update_view: bool = True,
    save_blend: bool = True,
) -> dict[str, Any]:
    code = textwrap.dedent(
        f"""\
        cam_name = {_py(camera_name)}
        cam_obj = bpy.data.objects.get(cam_name)
        cam_data = cam_obj.data if (cam_obj and cam_obj.type == 'CAMERA') else bpy.data.cameras.get(cam_name)
        if not cam_data:
            raise ValueError(f"Camera not found: {{cam_name}}")
        if not cam_obj:
            for o in bpy.data.objects:
                if o.type == 'CAMERA' and o.data == cam_data:
                    cam_obj = o
                    break

        v3d = cam_data.v3d
        applied = {{}}
        for k, v in ({_py(settings)}).items():
            if k == 'orbit_target_object':
                if v is None or v == '':
                    v3d.orbit_target_object = None
                    applied[k] = None
                else:
                    target_obj = bpy.data.objects.get(v)
                    if not target_obj:
                        raise ValueError(f"Target object not found: {{v}}")
                    v3d.orbit_target_object = target_obj
                    applied[k] = target_obj.name
            elif k == 'fps_collision_material':
                if v is None or v == '':
                    v3d.fps_collision_material = None
                    applied[k] = None
                else:
                    mat = bpy.data.materials.get(v)
                    if not mat:
                        raise ValueError(f"Collision material not found: {{v}}")
                    v3d.fps_collision_material = mat
                    applied[k] = mat.name
            elif hasattr(v3d, k):
                setattr(v3d, k, v)
                applied[k] = v
            else:
                raise ValueError(f"Unknown camera.v3d property: {{k}}")

        view_updated = False
        view_update_error = None
        if {_py(update_view)} and cam_obj and v3d.controls == 'ORBIT':
            _utils = _v3d_submodule('utils')
            if _utils is None or not hasattr(_utils, 'updateOrbitCameraView'):
                view_update_error = 'Verge3D utils module not found; camera view not re-oriented.'
            else:
                try:
                    _utils.updateOrbitCameraView(cam_obj, bpy.context.scene)
                    view_updated = True
                except Exception as _e:
                    view_update_error = str(_e)

        saved = False
        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True

        _res = {{
            'camera': cam_data.name,
            'applied': applied,
            'view_updated': view_updated,
            'view_update_error': view_update_error,
            'saved_blend': saved,
        }}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


async def blender_configure_object(
    config: Verge3DConfig,
    object_name: str,
    settings: dict[str, Any] | None = None,
    line_rendering: dict[str, Any] | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> dict[str, Any]:
    code = textwrap.dedent(
        f"""\
        obj_name = {_py(object_name)}
        obj = bpy.data.objects.get(obj_name)
        if not obj:
            raise ValueError(f"Object not found: {{obj_name}}")

        applied = {{}}
        for k, v in ({_py(settings or {})}).items():
            if k == 'clipping_plane_collection':
                if v is None or v == '':
                    obj.v3d.clipping_plane_collection = None
                    applied[k] = None
                else:
                    col = bpy.data.collections.get(v)
                    if not col:
                        raise ValueError(f"Collection not found: {{v}}")
                    obj.v3d.clipping_plane_collection = col
                    applied[k] = col.name
            elif hasattr(obj.v3d, k):
                setattr(obj.v3d, k, v)
                applied[k] = v
            else:
                raise ValueError(f"Unknown object.v3d property: {{k}}")

        applied_line = {{}}
        lr_in = {_py(line_rendering or {})}
        if lr_in:
            if not obj.data or not hasattr(obj.data, 'v3d') or not hasattr(obj.data.v3d, 'line_rendering_settings'):
                raise ValueError(f"Object '{{obj.name}}' (type {{obj.type}}) does not support line_rendering_settings.")
            lr = obj.data.v3d.line_rendering_settings
            for k, v in lr_in.items():
                if hasattr(lr, k):
                    setattr(lr, k, v)
                    applied_line[k] = v
                else:
                    raise ValueError(f"Unknown line_rendering_settings property: {{k}}")

        saved = False
        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True

        _res = {{
            'object': obj.name,
            'applied': applied,
            'line_rendering': applied_line,
            'saved_blend': saved,
        }}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


async def blender_configure_material(
    config: Verge3DConfig,
    material_name: str | None = None,
    material_settings: dict[str, Any] | None = None,
    image_compression: dict[str, str] | None = None,
    texture_anisotropy: str | None = None,
    noise_settings: dict[str, float] | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> dict[str, Any]:
    code = textwrap.dedent(
        f"""\
        updated = {{'material': {{}}, 'images': {{}}, 'nodes': []}}
        mname = {_py(material_name)}
        if mname:
            mat = bpy.data.materials.get(mname)
            if not mat:
                raise ValueError(f"Material not found: {{mname}}")
            for k, v in ({_py(material_settings or {})}).items():
                if hasattr(mat.v3d, k):
                    setattr(mat.v3d, k, v)
                    updated['material'][k] = v
                else:
                    raise ValueError(f"Unknown material.v3d property: {{k}}")

            aniso = {_py(texture_anisotropy)}
            noise_cfg = {_py(noise_settings or {})}
            if (aniso is not None or noise_cfg) and mat.use_nodes and mat.node_tree:
                for node in mat.node_tree.nodes:
                    if aniso is not None and node.type == 'TEX_IMAGE' and hasattr(node, 'v3d'):
                        node.v3d.anisotropy = str(aniso)
                        updated['nodes'].append({{'node': node.name, 'anisotropy': str(aniso)}})
                    if noise_cfg and node.type == 'TEX_NOISE' and hasattr(node, 'v3d'):
                        for nk, nv in noise_cfg.items():
                            if hasattr(node.v3d, nk):
                                setattr(node.v3d, nk, float(nv))
                        updated['nodes'].append({{'node': node.name, 'noise': noise_cfg}})

        for img_name, method in ({_py(image_compression or {})}).items():
            img = bpy.data.images.get(img_name)
            if not img:
                raise ValueError(f"Image not found: {{img_name}}")
            img.v3d.compression_method = str(method).upper()
            updated['images'][img_name] = str(method).upper()

        saved = False
        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True

        _res = {{'updated': updated, 'saved_blend': saved}}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


async def blender_configure_light(
    config: Verge3DConfig,
    light_name: str | None = None,
    shadow_settings: dict[str, Any] | None = None,
    lightprobe_name: str | None = None,
    lightprobe_settings: dict[str, Any] | None = None,
    blend_path: str | None = None,
    app_name: str | None = None,
    use_live_blender: bool = False,
    save_blend: bool = True,
) -> dict[str, Any]:
    code = textwrap.dedent(
        f"""\
        updated = {{'light': {{}}, 'lightprobe': {{}}}}
        lname = {_py(light_name)}
        if lname:
            lobj = bpy.data.objects.get(lname)
            ldata = lobj.data if (lobj and lobj.type == 'LIGHT') else bpy.data.lights.get(lname)
            if not ldata:
                raise ValueError(f"Light not found: {{lname}}")
            for k, v in ({_py(shadow_settings or {})}).items():
                if hasattr(ldata.v3d.shadow, k):
                    setattr(ldata.v3d.shadow, k, v)
                    updated['light'][k] = v
                else:
                    raise ValueError(f"Unknown light.v3d.shadow property: {{k}}")

        lpname = {_py(lightprobe_name)}
        if lpname:
            lpobj = bpy.data.objects.get(lpname)
            lpdata = lpobj.data if (lpobj and lpobj.type == 'LIGHT_PROBE') else bpy.data.lightprobes.get(lpname)
            if not lpdata:
                raise ValueError(f"LightProbe not found: {{lpname}}")
            for k, v in ({_py(lightprobe_settings or {})}).items():
                if k == 'influence_collection':
                    if v is None or v == '':
                        lpdata.v3d.influence_collection = None
                        updated['lightprobe'][k] = None
                    else:
                        col = bpy.data.collections.get(v)
                        if not col:
                            raise ValueError(f"Collection not found: {{v}}")
                        lpdata.v3d.influence_collection = col
                        updated['lightprobe'][k] = col.name
                elif hasattr(lpdata.v3d, k):
                    setattr(lpdata.v3d, k, v)
                    updated['lightprobe'][k] = v
                else:
                    raise ValueError(f"Unknown lightprobe.v3d property: {{k}}")

        saved = False
        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True

        _res = {{'updated': updated, 'saved_blend': saved}}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


async def blender_add_clipping_plane(
    config: Verge3DConfig,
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
) -> dict[str, Any]:
    code = textwrap.dedent(
        f"""\
        plane_name = {_py(name)}
        obj = bpy.data.objects.get(plane_name)
        created = False
        if obj is None:
            obj = bpy.data.objects.new(plane_name, None)
            bpy.context.scene.collection.objects.link(obj)
            obj.empty_display_type = 'ARROWS'
            created = True

        loc = {_py(location)}
        if loc is not None:
            obj.location = tuple(loc)
        rot = {_py(rotation_euler)}
        if rot is not None:
            obj.rotation_euler = tuple(rot)

        obj.v3d.clipping_plane = True
        col_name = {_py(affected_collection)}
        if col_name:
            col = bpy.data.collections.get(col_name)
            if not col:
                raise ValueError(f"Affected collection not found: {{col_name}}")
            obj.v3d.clipping_plane_collection = col
        obj.v3d.clipping_plane_negated = {_py(negated)}
        obj.v3d.clipping_plane_shadows = {_py(clip_shadows)}
        obj.v3d.clipping_plane_union = {_py(union_planes)}
        obj.v3d.clipping_plane_cross_section = {_py(cross_section)}
        cs_col = {_py(cross_section_color)}
        if cs_col is not None:
            obj.v3d.clipping_plane_color = tuple(cs_col)
        obj.v3d.clipping_plane_size = {_py(cross_section_size)}
        obj.v3d.clipping_plane_render_side = {_py(cross_section_render_side)}

        saved = False
        if {_py(save_blend)} and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True

        _res = {{
            'name': obj.name,
            'created': created,
            'location': list(obj.location),
            'rotation_euler': list(obj.rotation_euler),
            'affected_collection': obj.v3d.clipping_plane_collection.name if obj.v3d.clipping_plane_collection else None,
            'saved_blend': saved,
        }}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )


# Port of the Verge3D add-on's reexport.applySceneFixes() (addons/verge3d/reexport.py),
# extended to report every change it makes.
_SCENE_FIXES_CODE = textwrap.dedent(
    """\
    def _node_trees(tree, seen=None):
        seen = set() if seen is None else seen
        if tree is None or tree.as_pointer() in seen:
            return []
        seen.add(tree.as_pointer())
        out = [tree]
        for n in tree.nodes:
            if n.type == 'GROUP' and getattr(n, 'node_tree', None):
                out += _node_trees(n.node_tree, seen)
        return out

    def _apply_scene_fixes():
        fixes = []
        for mat in bpy.data.materials:
            if not (mat.use_nodes and mat.node_tree):
                continue
            for tree in _node_trees(mat.node_tree):
                has_disable_shadow = False
                removed = set()
                for node in tree.nodes:
                    if node.type == 'BSDF_PRINCIPLED' and node.distribution != 'GGX':
                        node.distribution = 'GGX'
                        fixes.append(f'Set GGX in {mat.name}:{tree.name}:{node.name}')
                    if node.type == 'MIX_SHADER' and node.label == 'Disable Shadow':
                        has_disable_shadow = True
                        removed.add(node)
                        for sock in node.inputs:
                            if sock != node.inputs[1]:
                                for link in sock.links:
                                    removed.add(link.from_node)
                        for sock in node.outputs:
                            for link in sock.links:
                                removed.add(link.to_node)
                if has_disable_shadow:
                    for node in list(removed):
                        tree.nodes.remove(node)
                    for node in tree.nodes:
                        if node.type == 'OUTPUT_MATERIAL' and node.target != 'ALL':
                            node.target = 'ALL'
                    fixes.append(f'Removed Disable Shadow node setup from {mat.name}:{tree.name}')
        for world in bpy.data.worlds:
            if getattr(world, 'sun_threshold', 0) != 0:
                world.sun_threshold = 0
                fixes.append(f'Disabled sun threshold on world {world.name}')
        return fixes
    """
)

_REEXPORT_SKIP_DIRS = {"node_modules", ".git", "v3d_app_data", "library_backup", "__pycache__"}


async def blender_scene_maintenance(
    config: Verge3DConfig,
    apply_fixes: bool = True,
    reexport: bool = False,
    reexport_folder: str | None = None,
    app_name: str | None = None,
    blend_path: str | None = None,
    force_glb: bool = False,
    save_blend: bool = True,
    use_live_blender: bool = False,
) -> dict[str, Any]:
    """Apply Verge3D scene fixes and/or batch re-export .blend files in a folder or app."""
    if reexport_folder or reexport:
        if reexport_folder:
            target_dir = Path(reexport_folder).expanduser().resolve()
        elif app_name:
            target_dir = resolve_app_dir(config, app_name)
        else:
            raise ValueError("reexport=True requires app_name or reexport_folder.")
        if not target_dir.is_dir():
            raise FileNotFoundError(f"Target folder not found: {target_dir}")
        blends = sorted(
            p
            for p in target_dir.rglob("*.blend")
            if not any(part in _REEXPORT_SKIP_DIRS for part in p.relative_to(target_dir).parts)
        )
        results = []
        for bf in blends:
            existing_gltf = bf.with_suffix(".gltf")
            existing_glb = bf.with_suffix(".glb")
            if force_glb or (existing_glb.is_file() and not existing_gltf.is_file()):
                fmt, out_p = "glb", existing_glb
            else:
                fmt, out_p = "gltf", existing_gltf

            code = _SCENE_FIXES_CODE + textwrap.dedent(
                f"""\
                fixes = _apply_scene_fixes() if {_py(apply_fixes)} else []
                op_name = 'v3d_glb' if {_py(fmt)} == 'glb' else 'v3d_gltf'
                ret = getattr(bpy.ops.export_scene, op_name)(filepath={_py(str(out_p))})
                saved = False
                if {_py(save_blend)} and fixes and bpy.data.filepath:
                    bpy.ops.wm.save_mainfile()
                    saved = True
                _res = {{
                    'blend': {_py(str(bf))},
                    'output': {_py(str(out_p))},
                    'exported': 'FINISHED' in ret,
                    'fixes': fixes,
                    'saved_blend': saved,
                }}
                """
            )
            try:
                await asyncio.to_thread(_guard_open_in_live_blender, config, bf, save_blend)
                r = await _run_in_headless_blender(config, code, blend_path=bf)
            except BlenderBridgeError as exc:
                r = {"blend": str(bf), "exported": False, "error": str(exc)}
            results.append(r)
        return {
            "folder": str(target_dir),
            "processed_count": len(results),
            "failed_count": sum(1 for r in results if not r.get("exported")),
            "results": results,
        }

    if not (blend_path or app_name or use_live_blender):
        raise ValueError("Specify blend_path, app_name, use_live_blender=True, or reexport_folder.")

    code = _SCENE_FIXES_CODE + textwrap.dedent(
        f"""\
        fixes = _apply_scene_fixes() if {_py(apply_fixes)} else []
        saved = False
        if {_py(save_blend)} and fixes and bpy.data.filepath:
            bpy.ops.wm.save_mainfile()
            saved = True
        _res = {{'blend': bpy.data.filepath, 'fixes': fixes, 'saved_blend': saved}}
        """
    )
    return await run_blender_payload(
        config,
        code,
        blend_path=blend_path,
        app_name=app_name,
        use_live_blender=use_live_blender,
        save_blend=save_blend,
    )
