"""glTF/GLB/XZ scene inspector, LZMA & KTX2 asset compression, single-HTML composer, and embed snippets."""

from __future__ import annotations

import base64
import json
import lzma
import os
import platform
import struct
import subprocess
from pathlib import Path
from typing import Any

from .apps import get_app_details, resolve_app_dir
from .config import Verge3DConfig


def _load_gltf_json(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load JSON payload from .gltf, .glb, .gltf.xz, or .glb.xz."""
    raw = path.read_bytes()
    meta: dict[str, Any] = {
        "path": str(path),
        "file_size_bytes": len(raw),
        "lzma_compressed": False,
        "format": "gltf",
    }

    name_lower = path.name.lower()
    if name_lower.endswith(".xz"):
        raw = lzma.decompress(raw)
        meta["lzma_compressed"] = True
        meta["decompressed_size_bytes"] = len(raw)
        name_lower = name_lower[:-3]

    if name_lower.endswith(".glb") or raw[:4] == b"glTF":
        meta["format"] = "glb"
        if len(raw) < 20:
            raise ValueError("Invalid GLB file: too small.")
        magic, version, total_length = struct.unpack_from("<4sII", raw, 0)
        if magic != b"glTF":
            raise ValueError("Invalid GLB magic header.")
        chunk_len, chunk_type = struct.unpack_from("<I4s", raw, 12)
        if chunk_type != b"JSON":
            raise ValueError("First GLB chunk is not JSON.")
        json_bytes = raw[20 : 20 + chunk_len]
        gltf = json.loads(json_bytes.decode("utf-8"))
        meta["glb_version"] = version
        meta["glb_total_length"] = total_length
    else:
        meta["format"] = "gltf"
        gltf = json.loads(raw.decode("utf-8"))

    return gltf, meta


def inspect_gltf_asset(
    config: Verge3DConfig,
    file_path: str | None = None,
    app_name: str | None = None,
) -> dict[str, Any]:
    """Deeply inspect a Verge3D glTF/GLB/XZ file and report scene entities & extensions."""
    if file_path:
        path = Path(file_path).expanduser().resolve()
    elif app_name:
        app_dir = resolve_app_dir(config, app_name)
        candidates = sorted(
            list(app_dir.glob("*.gltf"))
            + list(app_dir.glob("*.glb"))
            + list(app_dir.glob("*.gltf.xz"))
            + list(app_dir.glob("*.glb.xz"))
        )
        if not candidates:
            candidates = sorted(
                list(app_dir.rglob("*.gltf"))
                + list(app_dir.rglob("*.glb"))
                + list(app_dir.rglob("*.gltf.xz"))
                + list(app_dir.rglob("*.glb.xz"))
            )
        if not candidates:
            raise FileNotFoundError(f"No glTF/GLB files found in app '{app_name}'.")
        path = candidates[0]
    else:
        raise ValueError("Provide either file_path or app_name.")

    if not path.is_file():
        raise FileNotFoundError(f"glTF/GLB file not found: {path}")

    gltf, meta = _load_gltf_json(path)

    nodes = gltf.get("nodes", [])
    meshes = gltf.get("meshes", [])
    materials = gltf.get("materials", [])
    cameras = gltf.get("cameras", [])
    animations = gltf.get("animations", [])
    images = gltf.get("images", [])
    buffers = gltf.get("buffers", [])
    skins = gltf.get("skins", [])
    extensions_used = gltf.get("extensionsUsed", [])
    extensions_required = gltf.get("extensionsRequired", [])
    root_exts = gltf.get("extensions", {})

    # Extract Verge3D-specific extensions
    v3d_lights: list[dict[str, Any]] = []
    if "S8S_v3d_lights" in root_exts:
        for lt in root_exts["S8S_v3d_lights"].get("lights", []):
            shadow = lt.get("shadow") or {}
            v3d_lights.append(
                {
                    "name": lt.get("name"),
                    "type": lt.get("type"),
                    "intensity": lt.get("intensity"),
                    "shadow_enabled": shadow.get("enabled"),
                    "shadow_map_size": shadow.get("mapSize"),
                }
            )
    elif "KHR_lights_punctual" in root_exts:
        for lt in root_exts["KHR_lights_punctual"].get("lights", []):
            v3d_lights.append({"name": lt.get("name"), "type": lt.get("type")})

    v3d_clipping_planes = [
        cp.get("name")
        for cp in root_exts.get("S8S_v3d_clipping_planes", {}).get("clippingPlanes", [])
    ]
    v3d_light_probes = [
        lp.get("name")
        for lp in root_exts.get("S8S_v3d_light_probes", {}).get("lightProbes", [])
    ]

    # Summarize cameras
    cam_summary = []
    for c in cameras:
        c_ext = c.get("extensions", {}).get("S8S_v3d_camera", {})
        cam_summary.append(
            {
                "name": c.get("name"),
                "type": c.get("type"),
                "controls": c_ext.get("controls"),
                "orbit_target": c_ext.get("orbitTarget"),
                "orbit_min_distance": c_ext.get("orbitMinDistance"),
                "orbit_max_distance": c_ext.get("orbitMaxDistance"),
                "enable_pan": c_ext.get("enablePan"),
            }
        )

    # Summarize animations
    anim_summary = [
        {
            "name": a.get("name"),
            "channels": len(a.get("channels", [])),
            "samplers": len(a.get("samplers", [])),
        }
        for a in animations
    ]

    # Summarize images/textures
    img_summary = []
    for img in images:
        uri = img.get("uri", "")
        is_data_uri = uri.startswith("data:")
        img_summary.append(
            {
                "name": img.get("name"),
                "mimeType": img.get("mimeType"),
                "uri": "<embedded data URI>" if is_data_uri else uri,
                "is_ktx2": (img.get("mimeType") == "image/ktx2" or uri.lower().endswith(".ktx2")),
            }
        )

    # Companion .bin size check
    bin_info = []
    for b in buffers:
        uri = b.get("uri")
        entry: dict[str, Any] = {"byteLength": b.get("byteLength"), "uri": uri}
        if uri and not uri.startswith("data:"):
            bin_path = path.parent / uri
            if bin_path.is_file():
                entry["disk_size_bytes"] = bin_path.stat().st_size
            xz_path = path.parent / (uri + ".xz")
            if xz_path.is_file():
                entry["xz_size_bytes"] = xz_path.stat().st_size
        bin_info.append(entry)

    # Node names grouped by type
    mesh_nodes = [n.get("name") for n in nodes if "mesh" in n and n.get("name")]
    camera_nodes = [n.get("name") for n in nodes if "camera" in n and n.get("name")]
    all_node_names = [n.get("name") for n in nodes if n.get("name")]

    return {
        "file": meta,
        "asset": gltf.get("asset", {}),
        "extensions_used": extensions_used,
        "extensions_required": extensions_required,
        "verge3d_extensions": sorted(
            {k for k in extensions_used if k.startswith("S8S_")}
            | {k for k in root_exts.keys() if k.startswith("S8S_")}
        ),
        "counts": {
            "scenes": len(gltf.get("scenes", [])),
            "nodes": len(nodes),
            "meshes": len(meshes),
            "materials": len(materials),
            "cameras": len(cameras),
            "lights": len(v3d_lights),
            "animations": len(animations),
            "images": len(images),
            "skins": len(skins),
            "clipping_planes": len(v3d_clipping_planes),
            "light_probes": len(v3d_light_probes),
        },
        "objects": {
            "mesh_objects": mesh_nodes[:200],
            "camera_objects": camera_nodes,
            "all_named_nodes": all_node_names[:200],
        },
        "materials": [m.get("name") for m in materials if m.get("name")],
        "cameras": cam_summary,
        "lights": v3d_lights,
        "animations": anim_summary,
        "clipping_planes": v3d_clipping_planes,
        "light_probes": v3d_light_probes,
        "images": img_summary[:100],
        "buffers": bin_info,
    }


def compress_or_decompress_lzma(
    input_path: str,
    output_path: str | None = None,
    decompress: bool = False,
) -> dict[str, Any]:
    """Compress a file to Verge3D-compatible .xz (LZMA) or decompress an .xz file."""
    src = Path(input_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Input file not found: {src}")

    if decompress:
        if output_path:
            dst = Path(output_path).expanduser().resolve()
        elif src.name.lower().endswith(".xz"):
            dst = src.with_name(src.name[:-3])
        else:
            dst = src.with_suffix(src.suffix + ".out")
        dst.parent.mkdir(parents=True, exist_ok=True)
        raw = lzma.decompress(src.read_bytes())
        dst.write_bytes(raw)
        return {
            "action": "decompress",
            "source": str(src),
            "output": str(dst),
            "compressed_bytes": src.stat().st_size,
            "decompressed_bytes": len(raw),
        }

    dst = Path(output_path).expanduser().resolve() if output_path else Path(str(src) + ".xz")
    dst.parent.mkdir(parents=True, exist_ok=True)
    raw = src.read_bytes()
    with lzma.open(dst, "wb") as fout:
        fout.write(raw)
    out_size = dst.stat().st_size
    ratio = round((1.0 - (out_size / len(raw))) * 100.0, 2) if len(raw) > 0 else 0.0
    return {
        "action": "compress",
        "source": str(src),
        "output": str(dst),
        "original_bytes": len(raw),
        "compressed_bytes": out_size,
        "savings_percent": ratio,
    }


def compress_texture_ktx2(
    config: Verge3DConfig,
    input_path: str,
    output_path: str | None = None,
    method: str = "UASTC",
    generate_mipmaps: bool = True,
) -> dict[str, Any]:
    """Compress a PNG/JPEG image to KTX2 using Verge3D's bundled toktx binary."""
    toktx = config.get_toktx_path()
    if not toktx:
        raise FileNotFoundError(
            "Verge3D toktx binary not found. Ensure VERGE3D_ROOT points to your Verge3D installation."
        )
    src = Path(input_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Image file not found: {src}")

    dst = Path(output_path).expanduser().resolve() if output_path else src.with_suffix(".ktx2")
    dst.parent.mkdir(parents=True, exist_ok=True)

    method_u = method.upper()
    params = [str(toktx), "--encode"]
    if method_u in {"UASTC", "AUTO"}:
        params.extend(["uastc", "--zcmp"])
    elif method_u == "ETC1S":
        params.extend(["etc1s", "--clevel", "2", "--qlevel", "255"])
    else:
        raise ValueError("method must be 'UASTC', 'ETC1S', or 'AUTO'.")

    if generate_mipmaps:
        params.append("--genmipmap")
    params.extend([str(dst), str(src)])

    kwargs: dict[str, Any] = {"capture_output": True, "text": True}
    if platform.system() == "Windows":
        si = subprocess.STARTUPINFO()
        si.dwFlags = subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = si

    proc = subprocess.run(params, **kwargs)
    if proc.returncode != 0:
        raise RuntimeError(
            f"toktx failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )

    orig_bytes = src.stat().st_size
    out_bytes = dst.stat().st_size
    return {
        "compressed": True,
        "method": method_u,
        "mipmaps": generate_mipmaps,
        "source": str(src),
        "output": str(dst),
        "original_bytes": orig_bytes,
        "ktx2_bytes": out_bytes,
        "stderr": proc.stderr.strip() if proc.stderr else "",
    }


def compose_single_html(
    config: Verge3DConfig,
    glb_path: str,
    output_html_path: str,
    title: str = "Verge3D Interactive Scene",
    engine_path: Path | None = None,
) -> dict[str, Any]:
    """Bundle a .glb file + Verge3D engine into a self-contained single-file .html."""
    if not config.verge3d_root:
        raise FileNotFoundError("Verge3D installation root not found.")

    glb = Path(glb_path).expanduser().resolve()
    if not glb.is_file():
        raise FileNotFoundError(f"GLB file not found: {glb}")

    out_html = Path(output_html_path).expanduser().resolve()
    out_html.parent.mkdir(parents=True, exist_ok=True)

    root = config.verge3d_root
    if engine_path is None or not engine_path.is_file():
        cfg_v3d = config.config_dir / "v3d.js"
        engine_path = cfg_v3d if cfg_v3d.is_file() else (root / "build" / "v3d.js")
    if not engine_path.is_file():
        raise FileNotFoundError(f"Verge3D runtime v3d.js not found at {engine_path}")

    def to_data_uri(p: Path, mime: str) -> str:
        return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"

    glb_uri = to_data_uri(glb, "model/gltf-binary")
    v3d_js = engine_path.read_text(encoding="utf-8")
    player_dir = root / "player"
    html_tpl = (player_dir / "embed.html").read_text(encoding="utf-8")
    css = (player_dir / "player.css").read_text(encoding="utf-8")
    js = (player_dir / "player.js").read_text(encoding="utf-8")

    svg_open = to_data_uri(player_dir / "media" / "fullscreen_open.svg", "image/svg+xml")
    svg_close = to_data_uri(player_dir / "media" / "fullscreen_close.svg", "image/svg+xml")
    favicon = to_data_uri(player_dir / "media" / "favicon-48x48.png", "image/png")

    css = css.replace("media/fullscreen_open.svg", svg_open).replace(
        "media/fullscreen_close.svg", svg_close
    )
    js = js.replace("params.load", f"params.load || '{glb_uri}'")

    composed = (
        html_tpl.replace("%TITLE%", title)
        .replace("%FAVICON%", favicon)
        .replace("%V3D%", v3d_js)
        .replace("%CSS%", css)
        .replace("%JS%", js)
    )
    out_html.write_text(composed, encoding="utf-8")
    return {
        "created": True,
        "glb_source": str(glb),
        "output_html": str(out_html),
        "title": title,
        "size_bytes": out_html.stat().st_size,
        "size_mb": round(out_html.stat().st_size / (1024 * 1024), 2),
    }


def get_integration_snippets(
    config: Verge3DConfig,
    app_name: str | None = None,
    embed_url: str | None = None,
    width: str = "100%",
    height: str = "600px",
) -> dict[str, Any]:
    """Return iframe embed HTML, WordPress/Shopify bundled plugin paths, and JS bridge boilerplate."""
    root = config.verge3d_root
    url = embed_url
    if not url and app_name:
        info = get_app_details(config, app_name)
        url = info["urls"]["main_html"] or f"{config.app_manager_url}/applications/{app_name}/{app_name}.html"
    if not url:
        url = f"{config.app_manager_url}/applications/<app_name>/<app_name>.html"

    iframe_html = (
        f'<iframe id="v3d_iframe" src="{url}" '
        f'width="{width}" height="{height}" '
        f'frameborder="0" allow="fullscreen; xr-spatial-tracking; gyroscope; accelerometer" '
        f'allowfullscreen style="border:0;"></iframe>'
    )

    external_interface_js = """// In your Verge3D app's <app_name>.js inside prepareExternalInterface(app):
function prepareExternalInterface(app) {
    app.ExternalInterface.setColor = function(materialName, hexColor) {
        const mat = app.scene.getObjectByName(materialName)?.material
            || v3d.SceneUtils.getMaterialByName(app, materialName);
        if (mat && mat.color) mat.color.set(hexColor);
    };
}

// Calling a Puzzles procedure from JavaScript (inside runCode or parent page):
// v3d.puzzles.procedures.myPuzzleProcedure(arg1, arg2);
"""

    wp_zip = (root / "wordpress" / "verge3d.zip") if root else None
    shopify_dir = (root / "shopify") if root else None
    shopify_files = (
        [str(p) for p in sorted(shopify_dir.iterdir()) if p.is_file()]
        if (shopify_dir and shopify_dir.is_dir())
        else []
    )

    return {
        "app_name": app_name,
        "embed_url": url,
        "iframe_html": iframe_html,
        "external_interface_boilerplate": external_interface_js,
        "wordpress_plugin_zip": str(wp_zip) if (wp_zip and wp_zip.is_file()) else None,
        "shopify_templates": shopify_files,
    }
