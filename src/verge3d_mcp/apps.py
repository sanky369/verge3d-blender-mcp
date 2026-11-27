"""Local Verge3D application inspection, template listing, and safe file management."""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from .config import Verge3DConfig

RUNTIME_MODULES = [
    "v3d.js",
    "opentype.js",
    "basis_transcoder.js",
    "basis_transcoder.wasm",
    "ammo.wasm.js",
    "ammo.wasm.wasm",
]

IGNORED_DIRS = {"node_modules", ".git", "__pycache__"}


def _is_hidden(path: Path) -> bool:
    return (
        path.name.startswith(".")
        or "v3d_app_data" in path.parts
        or "library_backup" in path.parts
    )


def _find_main_file(app_name: str, files: list[Path]) -> Path | None:
    if not files:
        return None
    for f in files:
        if f.name in {"index.html", "index.htm"}:
            return f
    return max(
        files,
        key=lambda f: difflib.SequenceMatcher(None, f.name, app_name).ratio(),
    )


def _sort_htmls(app_name: str, files: list[Path]) -> list[Path]:
    """Order HTML files like App Manager's sortHTMLs: index files first, then the file
    whose name best matches the app name, then the rest."""
    indices = sorted(f for f in files if "index.htm" in f.name)
    others = [f for f in files if "index.htm" not in f.name]
    others.sort(key=lambda f: (-difflib.SequenceMatcher(None, f.name, app_name).ratio(), str(f)))
    return indices + others


def _find_puzzles_html(app_name: str, htmls: list[Path]) -> Path | None:
    """App Manager opens the Puzzles editor on the first Puzzles-based HTML file."""
    for h in _sort_htmls(app_name, htmls):
        if _has_marker(h, "__V3D_PUZZLES__"):
            return h
    return None


def _has_marker(path: Path, marker: str) -> bool:
    try:
        return marker in path.read_text(encoding="latin_1", errors="ignore")
    except OSError:
        return False


def resolve_app_dir(config: Verge3DConfig, app_name: str) -> Path:
    """Resolve and validate an application directory inside Verge3D's apps folder."""
    if not app_name or "/" in app_name or "\\" in app_name or app_name in {".", ".."}:
        raise ValueError(f"Invalid app_name: '{app_name}'")
    apps_dir = config.resolve_apps_dir()
    app_dir = (apps_dir / app_name).resolve()
    if app_dir.parent != apps_dir:
        raise ValueError(f"Path traversal detected for app_name: '{app_name}'")
    if not app_dir.is_dir():
        raise FileNotFoundError(f"Verge3D application '{app_name}' not found in {apps_dir}")
    return app_dir


def resolve_app_file(config: Verge3DConfig, app_name: str, rel_path: str) -> Path:
    """Safely resolve a file path inside an application's folder."""
    app_dir = resolve_app_dir(config, app_name)
    target = (app_dir / rel_path).resolve()
    try:
        target.relative_to(app_dir)
    except ValueError as exc:
        raise ValueError(f"Path '{rel_path}' escapes application directory '{app_name}'") from exc
    return target


def list_local_apps(config: Verge3DConfig) -> list[dict[str, Any]]:
    """Scan the Verge3D applications directory and summarize every app."""
    apps_dir = config.resolve_apps_dir()
    base_url = config.app_manager_url
    results: list[dict[str, Any]] = []

    if not apps_dir.is_dir():
        return results

    for entry in sorted(apps_dir.iterdir()):
        if not entry.is_dir() or _is_hidden(entry):
            continue

        all_files = [
            p
            for p in entry.rglob("*")
            if p.is_file()
            and not any(part in IGNORED_DIRS for part in p.parts)
            and not _is_hidden(p.relative_to(entry))
        ]
        htmls = sorted(p for p in all_files if p.suffix.lower() == ".html")
        gltfs = sorted(p for p in all_files if p.suffix.lower() in {".gltf", ".glb"})
        blends = sorted(p for p in all_files if p.suffix.lower() == ".blend")
        maxs = sorted(p for p in all_files if p.suffix.lower() == ".max")
        mayas = sorted(p for p in all_files if p.suffix.lower() in {".ma", ".mb"})

        puzzles_html = _find_puzzles_html(entry.name, htmls)
        has_puzzles = puzzles_html is not None
        main_html = _find_main_file(entry.name, htmls)

        app_item: dict[str, Any] = {
            "name": entry.name,
            "title": entry.name.replace("_", " ").title(),
            "dir": str(entry),
            "html": [str(p.relative_to(entry)).replace("\\", "/") for p in htmls],
            "gltf": [str(p.relative_to(entry)).replace("\\", "/") for p in gltfs],
            "blend": [str(p.relative_to(entry)).replace("\\", "/") for p in blends],
            "max": [str(p.relative_to(entry)).replace("\\", "/") for p in maxs],
            "maya": [str(p.relative_to(entry)).replace("\\", "/") for p in mayas],
            "has_puzzles": has_puzzles,
            "urls": {
                "manage": f"{base_url}/manage/?app={entry.name}",
                "main_html": (
                    f"{base_url}/applications/{entry.name}/{main_html.relative_to(entry).as_posix()}"
                    if main_html
                    else None
                ),
                "puzzles": (
                    f"{base_url}/applications/{entry.name}/{puzzles_html.relative_to(entry).as_posix()}?logic=visual_logic.xml"
                    if puzzles_html
                    else None
                ),
            },
        }
        results.append(app_item)
    return results


def get_app_details(config: Verge3DConfig, app_name: str) -> dict[str, Any]:
    """Return deep inspection details for a specific Verge3D application."""
    app_dir = resolve_app_dir(config, app_name)
    base_url = config.app_manager_url

    all_files: list[Path] = []
    total_size = 0
    for p in app_dir.rglob("*"):
        if p.is_file() and not any(part in IGNORED_DIRS for part in p.parts):
            all_files.append(p)
            try:
                total_size += p.stat().st_size
            except OSError:
                pass

    visible_files = [p for p in all_files if not _is_hidden(p.relative_to(app_dir))]
    htmls = sorted(p for p in visible_files if p.suffix.lower() == ".html")
    jss = sorted(p for p in visible_files if p.suffix.lower() == ".js")
    csss = sorted(p for p in visible_files if p.suffix.lower() == ".css")
    gltfs = sorted(p for p in visible_files if p.suffix.lower() in {".gltf", ".glb"})
    xzs = sorted(p for p in visible_files if p.suffix.lower() == ".xz")
    ktx2s = sorted(p for p in visible_files if p.suffix.lower() == ".ktx2")
    blends = sorted(p for p in visible_files if p.suffix.lower() == ".blend")

    modules_present = [m for m in RUNTIME_MODULES if (app_dir / m).is_file()]

    template_meta: dict[str, Any] = {}
    tpl_json = app_dir / "v3d_app_data" / "template.json"
    if tpl_json.is_file():
        try:
            raw = json.loads(tpl_json.read_text(encoding="utf-8"))
            template_meta = {
                "template_name": raw.get("name"),
                "tracked_files": sorted(raw.get("files", {}).keys()),
            }
        except (OSError, json.JSONDecodeError):
            pass

    backup_dir = app_dir / "v3d_app_data" / "puzzles_backup"
    puzzles_backups = (
        sorted(p.name for p in backup_dir.glob("*.xml")) if backup_dir.is_dir() else []
    )

    main_html = _find_main_file(app_name, htmls)
    puzzles_html = _find_puzzles_html(app_name, htmls)
    template_js = [p for p in jss if _has_marker(p, "__V3D_TEMPLATE__")]
    main_js = _find_main_file(app_name, template_js or jss)
    template_css = [p for p in csss if _has_marker(p, "__V3D_TEMPLATE__")]
    main_css = _find_main_file(app_name, template_css or csss)

    manifest_files = list(app_dir.rglob("manifest.json"))
    pwa_worker = app_dir / "v3d_pwa_cache.js"

    return {
        "name": app_name,
        "title": app_name.replace("_", " ").title(),
        "dir": str(app_dir),
        "total_files": len(all_files),
        "total_size_bytes": total_size,
        "total_size_mb": round(total_size / (1024 * 1024), 2),
        "template": template_meta,
        "modules_installed": modules_present,
        "main_files": {
            "html": main_html.relative_to(app_dir).as_posix() if main_html else None,
            "js": main_js.relative_to(app_dir).as_posix() if main_js else None,
            "css": main_css.relative_to(app_dir).as_posix() if main_css else None,
            "blend": blends[0].relative_to(app_dir).as_posix() if blends else None,
            "gltf": gltfs[0].relative_to(app_dir).as_posix() if gltfs else None,
        },
        "files": {
            "html": [p.relative_to(app_dir).as_posix() for p in htmls],
            "js": [p.relative_to(app_dir).as_posix() for p in jss],
            "css": [p.relative_to(app_dir).as_posix() for p in csss],
            "gltf": [p.relative_to(app_dir).as_posix() for p in gltfs],
            "compressed_xz": [p.relative_to(app_dir).as_posix() for p in xzs],
            "ktx2_textures": [p.relative_to(app_dir).as_posix() for p in ktx2s],
            "blend": [p.relative_to(app_dir).as_posix() for p in blends],
        },
        "puzzles": {
            "has_visual_logic_xml": (app_dir / "visual_logic.xml").is_file(),
            "has_visual_logic_js": (app_dir / "visual_logic.js").is_file(),
            "backup_count": len(puzzles_backups),
            "recent_backups": puzzles_backups[-10:],
        },
        "pwa": {
            "has_manifest": bool(manifest_files),
            "manifest_path": (
                manifest_files[0].relative_to(app_dir).as_posix() if manifest_files else None
            ),
            "has_service_worker": pwa_worker.is_file(),
        },
        "urls": {
            "manage": f"{base_url}/manage/?app={app_name}",
            "main_html": (
                f"{base_url}/applications/{app_name}/{main_html.relative_to(app_dir).as_posix()}"
                if main_html
                else None
            ),
            "puzzles_editor": (
                f"{base_url}/applications/{app_name}/{puzzles_html.relative_to(app_dir).as_posix()}?logic=visual_logic.xml"
                if puzzles_html
                else None
            ),
            "player_gltf": (
                f"{base_url}/player/player.html?load=../applications/{app_name}/{gltfs[0].relative_to(app_dir).as_posix()}"
                if gltfs
                else None
            ),
        },
    }


def list_templates(config: Verge3DConfig) -> dict[str, Any]:
    """List configured app templates from settings.json and template directories on disk."""
    settings = config.read_settings_json()
    configured = settings.get("appTemplates", [])
    disk_templates: list[str] = []
    if config.verge3d_root:
        tpl_dir = config.verge3d_root / "manager" / "templates"
        if tpl_dir.is_dir():
            disk_templates = sorted(p.name for p in tpl_dir.iterdir() if p.is_dir())
    return {
        "configured_templates": configured,
        "installed_template_dirs": disk_templates,
    }


def manage_app_files(
    config: Verge3DConfig,
    app_name: str,
    action: str,
    rel_path: str = "",
    content: str | None = None,
    max_chars: int = 100_000,
) -> dict[str, Any]:
    """List, read, write, or delete files inside a Verge3D app directory."""
    app_dir = resolve_app_dir(config, app_name)
    action = action.lower()

    if action == "list":
        base = resolve_app_file(config, app_name, rel_path) if rel_path else app_dir
        if not base.is_dir():
            raise FileNotFoundError(f"Directory not found: {base}")
        entries = []
        for p in sorted(base.rglob("*")):
            if any(part in IGNORED_DIRS for part in p.parts):
                continue
            rel = p.relative_to(app_dir).as_posix()
            entries.append(
                {
                    "path": rel,
                    "type": "dir" if p.is_dir() else "file",
                    "size_bytes": p.stat().st_size if p.is_file() else None,
                }
            )
        return {"app_name": app_name, "count": len(entries), "entries": entries[:500]}

    if not rel_path:
        raise ValueError(f"rel_path is required for action '{action}'")

    target = resolve_app_file(config, app_name, rel_path)

    if action == "read":
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        raw = target.read_text(encoding="utf-8", errors="replace")
        truncated = len(raw) > max_chars
        return {
            "app_name": app_name,
            "path": target.relative_to(app_dir).as_posix(),
            "size_bytes": target.stat().st_size,
            "truncated": truncated,
            "content": raw[:max_chars],
        }

    if action == "write":
        if content is None:
            raise ValueError("content is required for action 'write'")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        return {
            "written": True,
            "app_name": app_name,
            "path": target.relative_to(app_dir).as_posix(),
            "size_bytes": target.stat().st_size,
        }

    if action == "delete":
        if not target.exists():
            raise FileNotFoundError(f"File not found: {rel_path}")
        if target.is_dir():
            raise ValueError("Refusing to recursively delete directories; delete individual files or use verge3d_delete_app.")
        target.unlink()
        return {"deleted": True, "app_name": app_name, "path": rel_path}

    raise ValueError(f"Unknown action '{action}'. Use list, read, write, or delete.")
