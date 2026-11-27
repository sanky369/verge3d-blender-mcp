"""Verge3D Puzzles XML/JS inspection, backup management, libraries, and custom plugins."""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from .app_manager import AppManagerClient
from .apps import resolve_app_dir
from .config import Verge3DConfig


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def summarize_puzzles_xml(xml_text: str) -> dict[str, Any]:
    """Parse Verge3D visual_logic.xml and return a structured summary for agents."""
    root = ET.fromstring(xml_text)
    tabs: list[dict[str, Any]] = []
    all_variables: list[str] = []
    all_procedures: list[str] = []
    block_counts: Counter[str] = Counter()
    init_settings: dict[str, str] = {}

    for child in root:
        if _strip_ns(child.tag) == "tab":
            tab_name = child.attrib.get("name", "")
            tab_type = child.attrib.get("type", "")
            tab_active = child.attrib.get("active", "false").lower() == "true"

            tab_vars: list[str] = []
            tab_procs: list[str] = []
            tab_blocks: Counter[str] = Counter()

            for elem in child.iter():
                tag = _strip_ns(elem.tag)
                if tag == "variable" and elem.text:
                    tab_vars.append(elem.text.strip())
                elif tag == "block":
                    btype = elem.attrib.get("type", "unknown")
                    tab_blocks[btype] += 1
                    block_counts[btype] += 1
                    if btype in {"procedures_defnoreturn", "procedures_defreturn"}:
                        for f in elem:
                            if _strip_ns(f.tag) == "field" and f.attrib.get("name") == "NAME" and f.text:
                                tab_procs.append(f.text.strip())
                    elif btype == "initSettings":
                        for f in elem:
                            if _strip_ns(f.tag) == "field" and "name" in f.attrib:
                                init_settings[f.attrib["name"]] = (f.text or "").strip()

            all_variables.extend(tab_vars)
            all_procedures.extend(tab_procs)
            tabs.append(
                {
                    "name": tab_name,
                    "type": tab_type,
                    "active": tab_active,
                    "variables": sorted(set(tab_vars)),
                    "procedures": sorted(set(tab_procs)),
                    "block_count": sum(tab_blocks.values()),
                    "top_block_types": dict(tab_blocks.most_common(25)),
                }
            )

    return {
        "tab_count": len(tabs),
        "tabs": tabs,
        "total_blocks": sum(block_counts.values()),
        "variables": sorted(set(all_variables)),
        "procedures": sorted(set(all_procedures)),
        "init_settings": init_settings,
        "top_block_types": dict(block_counts.most_common(30)),
    }


def read_app_puzzles(
    config: Verge3DConfig,
    app_name: str,
    include_xml: bool = False,
    include_js: bool = False,
    max_chars: int = 100_000,
) -> dict[str, Any]:
    """Read and summarize an app's visual_logic.xml, visual_logic.js, and backups."""
    app_dir = resolve_app_dir(config, app_name)
    xml_path = app_dir / "visual_logic.xml"
    js_path = app_dir / "visual_logic.js"
    backup_dir = app_dir / "v3d_app_data" / "puzzles_backup"

    backups = (
        sorted(p.name for p in backup_dir.glob("*.xml")) if backup_dir.is_dir() else []
    )

    result: dict[str, Any] = {
        "app_name": app_name,
        "xml_path": str(xml_path),
        "xml_exists": xml_path.is_file(),
        "js_path": str(js_path),
        "js_exists": js_path.is_file(),
        "backups": backups,
    }

    if xml_path.is_file():
        xml_text = xml_path.read_text(encoding="utf-8", errors="replace")
        result["xml_size_bytes"] = xml_path.stat().st_size
        try:
            result["summary"] = summarize_puzzles_xml(xml_text)
        except ET.ParseError as exc:
            result["summary_error"] = f"XML parse error: {exc}"
        if include_xml:
            result["xml_truncated"] = len(xml_text) > max_chars
            result["xml"] = xml_text[:max_chars]

    if js_path.is_file():
        js_text = js_path.read_text(encoding="utf-8", errors="replace")
        result["js_size_bytes"] = js_path.stat().st_size
        if include_js:
            result["js_truncated"] = len(js_text) > max_chars
            result["js"] = js_text[:max_chars]

    return result


async def save_app_puzzles(
    client: AppManagerClient,
    config: Verge3DConfig,
    app_name: str,
    xml_content: str,
    js_content: str | None = None,
    xml_filename: str = "visual_logic.xml",
    js_filename: str = "visual_logic.js",
) -> dict[str, Any]:
    """Validate XML and save visual_logic.xml (+ optionally visual_logic.js) via App Manager."""
    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError as exc:
        raise ValueError(f"xml_content is not well-formed XML: {exc}") from exc
    if _strip_ns(root.tag) != "xml":
        raise ValueError("xml_content must be a Puzzles document whose root element is <xml>.")

    for label, fname, ext in (("xml_filename", xml_filename, ".xml"), ("js_filename", js_filename, ".js")):
        if (
            not fname
            or "/" in fname
            or "\\" in fname
            or fname in {".", ".."}
            or not fname.lower().endswith(ext)
        ):
            raise ValueError(f"{label} must be a plain '*{ext}' file name inside the app folder.")

    app_dir = resolve_app_dir(config, app_name)
    js_path = app_dir / js_filename
    keep_js = js_content is None
    if keep_js:
        # App Manager always rewrites the JS file, so resend the current content unchanged.
        js_content = js_path.read_text(encoding="utf-8") if js_path.is_file() else ""

    xml_url = f"/applications/{app_name}/{xml_filename}"
    code_url = f"/applications/{app_name}/{js_filename}"
    res = await client.save_puzzles(xml_url, xml_content, code_url, js_content or "")
    res["js_updated"] = not keep_js
    if keep_js:
        main_html = next(
            (p.name for p in sorted(app_dir.glob("*.html")) if "__V3D_PUZZLES__" in
             p.read_text(encoding="latin_1", errors="ignore")),
            None,
        )
        res["puzzles_editor_url"] = (
            f"{config.app_manager_url}/applications/{app_name}/{main_html}?logic={xml_filename}"
            if main_html
            else None
        )
        res["next_step"] = (
            "visual_logic.js was left unchanged. Open puzzles_editor_url and click Save so the "
            "Puzzles editor compiles the new XML into JS."
        )
    return res


def restore_puzzles_backup(
    config: Verge3DConfig, app_name: str, backup_filename: str
) -> dict[str, Any]:
    """Restore a timestamped Puzzles XML backup from v3d_app_data/puzzles_backup/."""
    app_dir = resolve_app_dir(config, app_name)
    backup_dir = app_dir / "v3d_app_data" / "puzzles_backup"
    if "/" in backup_filename or "\\" in backup_filename:
        raise ValueError("backup_filename must be a plain filename, not a path.")
    src = (backup_dir / backup_filename).resolve()
    if not src.is_file() or src.parent != backup_dir.resolve():
        raise FileNotFoundError(f"Backup '{backup_filename}' not found in {backup_dir}")

    dst = app_dir / "visual_logic.xml"
    # Back up the current file before overwriting
    if dst.is_file():
        pre_restore = backup_dir / "visual_logic_pre_restore.xml"
        shutil.copy2(dst, pre_restore)
    shutil.copy2(src, dst)
    return {
        "restored": True,
        "app_name": app_name,
        "backup_filename": backup_filename,
        "target": str(dst),
        "note": "Open the Puzzles Editor and click Save to regenerate visual_logic.js from the restored XML.",
    }


def _parse_library_categories(xml_path: Path) -> list[dict[str, Any]]:
    if not xml_path.is_file():
        return []
    tree = ET.parse(xml_path)
    root = tree.getroot()
    categories: list[dict[str, Any]] = []
    for child in root:
        if _strip_ns(child.tag) == "category":
            name = child.attrib.get("name", "")
            block_types = [
                el.attrib.get("type", "unknown")
                for el in child.iter()
                if _strip_ns(el.tag) == "block"
            ]
            categories.append(
                {
                    "name": name,
                    "block_count": len(block_types),
                    "block_types": block_types[:30],
                    "xml": ET.tostring(child, encoding="unicode"),
                }
            )
    return categories


async def manage_puzzles_library(
    client: AppManagerClient,
    config: Verge3DConfig,
    action: str,
    category_name: str = "",
    category_xml: str = "",
) -> dict[str, Any]:
    """Inspect or manage built-in and user Puzzles Library entries."""
    action = action.lower()
    builtin_path = (config.verge3d_root / "puzzles" / "library.xml") if config.verge3d_root else None
    user_path = config.resolve_apps_dir() / "my_library.xml"

    if action == "list_builtin":
        if not builtin_path or not builtin_path.is_file():
            raise FileNotFoundError("Built-in Verge3D puzzles/library.xml not found.")
        cats = _parse_library_categories(builtin_path)
        return {
            "library": str(builtin_path),
            "count": len(cats),
            "entries": [{"name": c["name"], "block_count": c["block_count"]} for c in cats],
        }

    if action == "get_builtin":
        if not builtin_path or not builtin_path.is_file():
            raise FileNotFoundError("Built-in Verge3D puzzles/library.xml not found.")
        for c in _parse_library_categories(builtin_path):
            if c["name"].lower() == category_name.lower():
                return c
        raise KeyError(f"Built-in library entry '{category_name}' not found.")

    if action == "list_user":
        cats = _parse_library_categories(user_path)
        return {
            "library": str(user_path),
            "count": len(cats),
            "entries": [{"name": c["name"], "block_count": c["block_count"]} for c in cats],
        }

    if action == "get_user":
        for c in _parse_library_categories(user_path):
            if c["name"].lower() == category_name.lower():
                return c
        raise KeyError(f"User library entry '{category_name}' not found.")

    if action == "add_user":
        if not category_xml.strip():
            raise ValueError("category_xml is required for add_user (e.g. <category name='...'>...</category>).")
        ET.fromstring(category_xml)
        return await client.save_puzzles_library_entry("/applications/my_library.xml", category_xml)

    if action == "delete_user":
        if not category_name:
            raise ValueError("category_name is required for delete_user.")
        return await client.delete_puzzles_library_entry("/applications/my_library.xml", category_name)

    raise ValueError(
        f"Unknown action '{action}'. Use list_builtin, get_builtin, list_user, get_user, add_user, or delete_user."
    )


async def manage_puzzles_plugins(
    client: AppManagerClient,
    config: Verge3DConfig,
    action: str,
    plugin_name: str = "",
    init_plug_content: str = "",
    blocks: dict[str, str] | None = None,
) -> dict[str, Any]:
    """List, read, or create Verge3D Puzzles plugins in puzzles/plugins/."""
    action = action.lower()

    if action == "list":
        plugins = await client.get_puzzles_plugins()
        return {"count": len(plugins), "plugins": plugins}

    if not config.verge3d_root:
        raise FileNotFoundError("Verge3D installation root not found.")
    plugins_dir = config.verge3d_root / "puzzles" / "plugins"

    if not plugin_name or "/" in plugin_name or "\\" in plugin_name or plugin_name in {".", ".."}:
        raise ValueError(f"Invalid plugin_name: '{plugin_name}'")
    plugin_dir = (plugins_dir / plugin_name).resolve()

    if action == "read":
        if not plugin_dir.is_dir():
            raise FileNotFoundError(f"Puzzles plugin '{plugin_name}' not found in {plugins_dir}")
        init_file = plugin_dir / "init.plug"
        block_contents: dict[str, str] = {}
        for bf in sorted(plugin_dir.glob("*.block")):
            block_contents[bf.stem] = bf.read_text(encoding="utf-8", errors="replace")
        return {
            "plugin_name": plugin_name,
            "dir": str(plugin_dir),
            "init_plug": init_file.read_text(encoding="utf-8", errors="replace") if init_file.is_file() else None,
            "blocks": block_contents,
        }

    if action == "create":
        if not init_plug_content.strip():
            raise ValueError("init_plug_content is required to create a Puzzles plugin.")
        if plugin_dir.parent != plugins_dir.resolve():
            raise ValueError(f"Invalid plugin_name: '{plugin_name}'")
        # App Manager only loads plugins from <verge3d_root>/puzzles/plugins
        # (server.py PuzzlesPluginHandler), which is often read-only (e.g. Program Files).
        try:
            plugin_dir.mkdir(parents=True, exist_ok=True)
            probe = plugin_dir / ".v3d_mcp_write_test"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
        except PermissionError as exc:
            raise PermissionError(
                f"Cannot write to {plugins_dir}. Verge3D only loads Puzzles plugins from this "
                "folder; it is read-only for the current user (typical for C:\\Program Files). "
                "Run the MCP server with permission to write there, grant your user write access "
                "to that folder, or install Verge3D in a user-writable location and set VERGE3D_ROOT."
            ) from exc
        (plugin_dir / "init.plug").write_text(init_plug_content, encoding="utf-8", newline="\n")
        written_blocks: list[str] = []
        for bname, bcontent in (blocks or {}).items():
            clean = bname.removesuffix(".block")
            if "/" in clean or "\\" in clean:
                raise ValueError(f"Invalid block name: '{bname}'")
            (plugin_dir / f"{clean}.block").write_text(bcontent, encoding="utf-8", newline="\n")
            written_blocks.append(f"{clean}.block")
        return {
            "created": True,
            "plugin_name": plugin_name,
            "dir": str(plugin_dir),
            "files": ["init.plug"] + written_blocks,
        }

    raise ValueError(f"Unknown action '{action}'. Use list, read, or create.")
