"""Async HTTP client for the local Verge3D App Manager server."""

from __future__ import annotations

import asyncio
import html
import json
import mimetypes
import os
import platform
import re
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .config import Verge3DConfig


class AppManagerError(RuntimeError):
    """Raised when the Verge3D App Manager returns an error or is unreachable."""


def _strip_html(raw: str) -> str:
    text = re.sub(r"<script\b[^>]*>.*?</script>", "", raw, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style\b[^>]*>.*?</style>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _extract_dialog_error(body: str) -> str | None:
    """Detect Verge3D App Manager error dialogs (dialog_error.tpl / error.tpl)."""
    if 'id="diaError"' in body or "id='diaError'" in body or "class=\"error-page\"" in body:
        m = re.search(
            r'<div[^>]*class="[^"]*dialog-text[^"]*"[^>]*>(.*?)</div>',
            body,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if m:
            return _strip_html(m.group(1))
        return _strip_html(body)
    return None


def _extract_download_url(body: str) -> str | None:
    """Extract `/dist/...zip` download link from App Manager dialog HTML."""
    m = re.search(r'href="(/dist/[^"]+)"', body)
    if m:
        return m.group(1)
    m = re.search(r"(/dist/[^\s\"'<>]+\.zip)", body)
    if m:
        return m.group(1)
    return None


def _extract_settings_js(body: str) -> dict[str, Any]:
    """Extract `const settingsJS = {...}` JSON from `/app_settings` HTML."""
    m = re.search(r"const\s+settingsJS\s*=\s*(\{.*?\})\s*(?:;|\r?\n)", body, flags=re.DOTALL)
    if not m:
        raise AppManagerError("Could not parse settingsJS from /app_settings response.")
    data: dict[str, Any] = json.loads(m.group(1))
    # Unescape webglErrorMsg if HTML-escaped by Mako/markupsafe
    if isinstance(data.get("webglErrorMsg"), str):
        data["webglErrorMsg"] = html.unescape(data["webglErrorMsg"])
    return data


def _extract_update_dialog_info(body: str) -> dict[str, Any]:
    """Parse available modules and files from `/update_app_info` HTML dialog."""
    err = _extract_dialog_error(body)
    if err:
        return {"needs_update": False, "message": err, "modules": [], "files": []}

    modules: list[dict[str, Any]] = []
    for m in re.finditer(
        r'<input[^>]*name="module"[^>]*value="([^"]+)"([^>]*)>',
        body,
        flags=re.IGNORECASE,
    ):
        modules.append({"name": m.group(1), "checked": "checked" in m.group(2).lower()})

    files: list[dict[str, Any]] = []
    for m in re.finditer(
        r'<input[^>]*name="file"[^>]*value="([^"]+)"([^>]*)>',
        body,
        flags=re.IGNORECASE,
    ):
        files.append({"name": m.group(1), "checked": "checked" in m.group(2).lower()})

    return {
        "needs_update": bool(modules or files),
        "modules": modules,
        "files": files,
    }


class AppManagerClient:
    """HTTP client wrapping all Verge3D App Manager server endpoints."""

    def __init__(self, config: Verge3DConfig) -> None:
        self.config = config

    @property
    def base_url(self) -> str:
        return self.config.app_manager_url

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout if timeout is not None else self.config.http_timeout,
            follow_redirects=False,
        )

    async def ping(self) -> bool:
        try:
            async with self._client(timeout=3.0) as client:
                r = await client.get("/ping")
                return r.status_code == 200 and "PONG" in r.text
        except httpx.HTTPError:
            return False

    async def get_status(self) -> dict[str, Any]:
        running = await self.ping()
        status: dict[str, Any] = {
            "running": running,
            "url": self.base_url,
            "flavor": self.config.flavor,
            "product_name": self.config.product_name,
            "verge3d_root": str(self.config.verge3d_root) if self.config.verge3d_root else None,
            "apps_dir": str(self.config.resolve_apps_dir()),
            "config_dir": str(self.config.config_dir),
            "package": self.config.get_package_info(),
        }
        if running:
            async with self._client(timeout=10.0) as client:
                r_prev, r_eng, r_out, r_man = await asyncio.gather(
                    client.get("/get_preview_dir"),
                    client.get("/get_engine_path"),
                    client.get("/is_runtime_outdated"),
                    client.get("/settings/get_manual_url"),
                    return_exceptions=True,
                )
                if isinstance(r_prev, httpx.Response) and r_prev.status_code == 200:
                    status["preview_dir"] = r_prev.text.strip()
                if isinstance(r_eng, httpx.Response) and r_eng.status_code == 200:
                    status["engine_path"] = r_eng.text.strip()
                if isinstance(r_out, httpx.Response) and r_out.status_code == 200:
                    status["runtime_outdated"] = r_out.text.strip() == "1"
                if isinstance(r_man, httpx.Response) and r_man.status_code == 200:
                    status["manual_url"] = r_man.text.strip()

        settings = self.config.read_settings_json()
        if settings:
            status["theme"] = settings.get("theme")
            status["external_interface"] = settings.get("externalInterface")
            status["has_license_key"] = bool(settings.get("licenseKey"))
            status["license_key_version"] = settings.get("licenseKeyVersion")
        return status

    async def start_server(self, wait_seconds: float = 10.0) -> dict[str, Any]:
        if await self.ping():
            return {"status": "already_running", "url": self.base_url}

        if not self.config.verge3d_root:
            raise AppManagerError(
                "Verge3D installation directory not found. Set VERGE3D_ROOT environment variable."
            )
        server_py = self.config.verge3d_root / "manager" / "server.py"
        if not server_py.is_file():
            raise AppManagerError(f"App Manager server.py not found at {server_py}")

        py_exe = self.config.get_verge3d_python()
        if not py_exe:
            raise AppManagerError("Could not locate Python executable to launch Verge3D App Manager.")

        args = [str(py_exe), str(server_py), self.config.flavor]
        kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if platform.system() == "Windows":
            kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        else:
            kwargs["start_new_session"] = True
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH"}
            }
            kwargs["env"] = env

        proc = subprocess.Popen(args, **kwargs)
        deadline = asyncio.get_event_loop().time() + wait_seconds
        while asyncio.get_event_loop().time() < deadline:
            if await self.ping():
                return {"status": "started", "pid": proc.pid, "url": self.base_url}
            await asyncio.sleep(0.3)

        return {
            "status": "starting",
            "pid": proc.pid,
            "url": self.base_url,
            "warning": f"Process spawned but /ping did not respond within {wait_seconds}s.",
        }

    async def stop_server(self) -> dict[str, Any]:
        if not await self.ping():
            return {"status": "not_running"}
        try:
            async with self._client(timeout=5.0) as client:
                await client.get("/stop")
        except httpx.HTTPError:
            pass
        return {"status": "stopped"}

    async def restart_server(self, wait_seconds: float = 10.0) -> dict[str, Any]:
        if not await self.ping():
            return await self.start_server(wait_seconds=wait_seconds)
        try:
            async with self._client(timeout=5.0) as client:
                await client.get("/restart")
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.8)
        deadline = asyncio.get_event_loop().time() + wait_seconds
        while asyncio.get_event_loop().time() < deadline:
            if await self.ping():
                return {"status": "restarted", "url": self.base_url}
            await asyncio.sleep(0.3)
        return {"status": "restarting", "warning": "Server did not respond yet after restart."}

    async def get_logs(self, tail: int = 100) -> list[str]:
        async with self._client(timeout=10.0) as client:
            r = await client.get("/log")
            r.raise_for_status()
            text = re.sub(r"^<pre>|</pre>$", "", r.text.strip(), flags=re.IGNORECASE)
            lines = [html.unescape(ln) for ln in re.split(r"<br\s*/?>", text, flags=re.IGNORECASE)]
            lines = [ln for ln in lines if ln.strip()]
            return lines[-tail:] if tail > 0 else lines

    async def get_preview_dir(self) -> Path:
        async with self._client(timeout=10.0) as client:
            r = await client.get("/get_preview_dir")
            r.raise_for_status()
            return Path(r.text.strip())

    async def get_engine_path(self) -> Path:
        async with self._client(timeout=10.0) as client:
            r = await client.get("/get_engine_path")
            r.raise_for_status()
            return Path(r.text.strip())

    async def list_apps_raw(self) -> list[dict[str, Any]]:
        async with self._client(timeout=15.0) as client:
            r = await client.get("/test/app_list")
            r.raise_for_status()
            return r.json().get("appList", [])

    async def create_app(
        self,
        app_name: str,
        template_name: str = "Standard Light",
        display_name: str | None = None,
        copy_opentype_module: bool = True,
        copy_physics_module: bool = False,
        copy_ktx2_module: bool = True,
    ) -> dict[str, Any]:
        payload = {
            "app_name": app_name,
            "app_name_disp": display_name or app_name.replace("_", " ").title(),
            "template_name": template_name,
            "copy_opentype_module": "1" if copy_opentype_module else "0",
            "copy_physics_module": "1" if copy_physics_module else "0",
            "copy_ktx2_module": "1" if copy_ktx2_module else "0",
        }
        async with self._client(timeout=60.0) as client:
            r = await client.post("/create", data=payload)
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return {
                "created": True,
                "app_name": app_name,
                "template": template_name,
                "app_dir": str(self.config.resolve_apps_dir() / app_name),
                "manage_url": f"{self.base_url}/manage/?app={app_name}",
                "app_url": f"{self.base_url}/applications/{app_name}/{app_name}.html",
                "modules": {
                    "v3d": True,
                    "opentype": copy_opentype_module,
                    "physics": copy_physics_module,
                    "ktx2": copy_ktx2_module,
                },
            }

    async def delete_app(self, app_name: str) -> dict[str, Any]:
        async with self._client(timeout=30.0) as client:
            r = await client.get("/delete", params={"app": app_name})
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return {"deleted": True, "app_name": app_name, "moved_to_trash": True}

    async def get_app_settings(self, app_name: str) -> dict[str, Any]:
        async with self._client(timeout=20.0) as client:
            r = await client.get("/app_settings", params={"app": app_name})
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return _extract_settings_js(r.text)

    async def save_app_settings(
        self, app_name: str, settings: dict[str, Any], auto_refresh_worker: bool = True
    ) -> dict[str, Any]:
        body = dict(settings)
        body["app"] = app_name
        # Convert Python booleans for offlinePWA to Verge3D's string 'true'/'false'
        if "offlinePWA" in body and isinstance(body["offlinePWA"], bool):
            body["offlinePWA"] = "true" if body["offlinePWA"] else "false"
        async with self._client(timeout=30.0) as client:
            r = await client.post("/app_settings/save", json=body)
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
        worker_refreshed = False
        if auto_refresh_worker and body.get("offlinePWA") == "true":
            worker_refreshed = True
        return {
            "saved": True,
            "app_name": app_name,
            "updated_keys": sorted(k for k in body.keys() if k != "app"),
            "service_worker_updated": worker_refreshed,
        }

    async def upload_app_image(self, app_name: str, image_path: str | Path) -> dict[str, Any]:
        path = Path(image_path).expanduser().resolve()
        if not path.is_file():
            raise AppManagerError(f"Image file not found: {path}")
        mime, _ = mimetypes.guess_type(str(path))
        if mime not in {"image/jpeg", "image/png", "image/webp", "image/svg+xml"}:
            raise AppManagerError(
                f"Unsupported image MIME type '{mime}'. Allowed: jpeg, png, webp, svg+xml."
            )
        async with self._client(timeout=30.0) as client:
            files = {"image": (path.name, path.read_bytes(), mime)}
            r = await client.post("/app_settings/save_image", data={"app": app_name}, files=files)
            r.raise_for_status()
            url = r.text.strip()
            if not url:
                raise AppManagerError(f"Failed to upload image '{path.name}' to app '{app_name}'.")
            return {
                "uploaded": True,
                "app_name": app_name,
                "filename": path.name,
                "url": url,
                "full_url": f"{self.base_url}{url}",
            }

    async def update_service_worker(self, app_name: str) -> dict[str, Any]:
        async with self._client(timeout=30.0) as client:
            r = await client.get("/app_settings/update_worker", params={"app": app_name})
            r.raise_for_status()
            ok = r.text.strip() == "ok"
            if not ok:
                raise AppManagerError(f"Service worker update failed for '{app_name}'.")
            return {"updated": True, "app_name": app_name}

    async def get_update_app_info(self, app_name: str) -> dict[str, Any]:
        async with self._client(timeout=20.0) as client:
            r = await client.get("/update_app_info", params={"app": app_name})
            r.raise_for_status()
            return _extract_update_dialog_info(r.text)

    async def update_app(
        self,
        app_name: str,
        modules: list[str] | None = None,
        files: list[str] | None = None,
    ) -> dict[str, Any]:
        if modules is None and files is None:
            info = await self.get_update_app_info(app_name)
            if not info["needs_update"]:
                return {
                    "updated": False,
                    "app_name": app_name,
                    "message": info.get("message", "Application is already up to date."),
                }
            modules = [m["name"] for m in info["modules"] if m.get("checked", True)]
            files = [f["name"] for f in info["files"] if f.get("checked", True)]

        form_items: list[tuple[str, str]] = [("app", app_name)]
        for m in modules or []:
            form_items.append(("module", m))
        for f in files or []:
            form_items.append(("file", f))

        async with self._client(timeout=60.0) as client:
            r = await client.post("/update_app", data=form_items)
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return {
                "updated": True,
                "app_name": app_name,
                "modules": modules or [],
                "files": files or [],
                "summary": _strip_html(r.text),
            }

    async def update_all_apps(self) -> dict[str, Any]:
        async with self._client(timeout=180.0) as client:
            r = await client.get("/update_all_apps")
            r.raise_for_status()
            return {"updated": True, "output": _strip_html(r.text)}

    async def create_app_zip(
        self, app_name: str, save_to: str | Path | None = None
    ) -> dict[str, Any]:
        async with self._client(timeout=180.0) as client:
            r = await client.get("/storage/create_app_zip", params={"app": app_name})
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            dl_path = _extract_download_url(r.text)
            if not dl_path:
                raise AppManagerError("ZIP created but download URL not found in response.")
            result: dict[str, Any] = {
                "created": True,
                "app_name": app_name,
                "download_path": dl_path,
                "download_url": f"{self.base_url}{dl_path}",
            }
            if save_to:
                dest = Path(save_to).expanduser().resolve()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dl = await client.get(dl_path)
                dl.raise_for_status()
                dest.write_bytes(dl.content)
                result["saved_to"] = str(dest)
                result["size_bytes"] = len(dl.content)
            return result

    async def import_app_zip(self, zip_path: str | Path) -> dict[str, Any]:
        path = Path(zip_path).expanduser().resolve()
        if not path.is_file():
            raise AppManagerError(f"ZIP file not found: {path}")
        async with self._client(timeout=180.0) as client:
            files = {"file": (path.name, path.read_bytes(), "application/zip")}
            r = await client.post("/storage/drop_app_zip", files=files)
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return {"imported": True, "source_zip": str(path), "summary": _strip_html(r.text)}

    async def save_puzzles(
        self, xml_url: str, xml_content: str, code_url: str, js_content: str
    ) -> dict[str, Any]:
        async with self._client(timeout=30.0) as client:
            r = await client.post(
                "/storage/xml",
                data={
                    "xmlURL": xml_url,
                    "xml": xml_content,
                    "codeURL": code_url,
                    "code": js_content,
                },
            )
            r.raise_for_status()
            return {"saved": True, "xml_url": xml_url, "code_url": code_url}

    async def save_puzzles_library_entry(self, xml_url: str, category_xml: str) -> dict[str, Any]:
        async with self._client(timeout=30.0) as client:
            r = await client.post(
                "/storage/xml/library",
                data={"xmlURL": xml_url, "xml": category_xml},
            )
            r.raise_for_status()
            return {"added": True, "library_url": xml_url}

    async def delete_puzzles_library_entry(
        self, xml_url: str, category_name: str
    ) -> dict[str, Any]:
        async with self._client(timeout=30.0) as client:
            r = await client.post(
                "/storage/xml/libdelete",
                data={"xmlURL": xml_url, "xml": "", "codeURL": category_name},
            )
            r.raise_for_status()
            return {"deleted": True, "category": category_name}

    async def get_puzzles_plugins(self) -> list[dict[str, Any]]:
        async with self._client(timeout=15.0) as client:
            r = await client.get("/puzzles/plugin_list")
            r.raise_for_status()
            return r.json().get("pluginList", [])

    async def save_global_settings(
        self, settings: dict[str, Any], restart: bool = False
    ) -> dict[str, Any]:
        async with self._client(timeout=20.0) as client:
            r = await client.post("/settings/save", json=settings)
            r.raise_for_status()
        res: dict[str, Any] = {
            "saved": True,
            "updated_keys": sorted(settings.keys()),
        }
        if restart:
            res["restart"] = await self.restart_server()
        return res

    async def enter_license_key(self, key: str) -> dict[str, Any]:
        async with self._client(timeout=60.0) as client:
            r = await client.post("/enterkey", data={"key": key.strip()})
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return {"activated": True, "summary": _strip_html(r.text)}

    async def create_native_app(
        self,
        app_name: str,
        template_name: str,
        target_platform: str,
        display_name: str,
        app_id: str,
        app_version: str = "0.1.0",
        app_description: str = "",
        author_name: str = "",
        author_email: str = "",
        author_website: str = "",
        show_fullscreen: bool = False,
        save_to: str | Path | None = None,
    ) -> dict[str, Any]:
        payload = {
            "app": app_name,
            "templateName": template_name.lower(),
            "targetPlatform": target_platform,
            "appName": display_name,
            "appID": app_id,
            "appVersion": app_version,
            "appDescription": app_description,
            "authorName": author_name,
            "authorEmail": author_email,
            "authorWebsite": author_website,
            "showFullscreen": "true" if show_fullscreen else "false",
        }
        async with self._client(timeout=600.0) as client:
            r = await client.post("/create_native_app/do", data=payload)
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            dl_path = _extract_download_url(r.text)
            if not dl_path:
                raise AppManagerError("Native app build completed but download URL was missing.")
            result: dict[str, Any] = {
                "created": True,
                "app_name": app_name,
                "template": template_name.lower(),
                "target_platform": target_platform,
                "download_path": dl_path,
                "download_url": f"{self.base_url}{dl_path}",
            }
            if save_to:
                dest = Path(save_to).expanduser().resolve()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dl = await client.get(dl_path)
                dl.raise_for_status()
                dest.write_bytes(dl.content)
                result["saved_to"] = str(dest)
                result["size_bytes"] = len(dl.content)
            return result

    async def create_scorm_package(
        self,
        app_name: str,
        course_name: str,
        course_id: str,
        default_item_title: str = "Run App",
        save_to: str | Path | None = None,
    ) -> dict[str, Any]:
        payload = {
            "app": app_name,
            "courseName": course_name,
            "courseID": course_id,
            "defaultItemTitle": default_item_title,
        }
        async with self._client(timeout=300.0) as client:
            r = await client.post("/create_scorm/do", data=payload)
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            dl_path = _extract_download_url(r.text)
            if not dl_path:
                raise AppManagerError("SCORM package created but download URL was missing.")
            result: dict[str, Any] = {
                "created": True,
                "app_name": app_name,
                "course_name": course_name,
                "course_id": course_id,
                "download_path": dl_path,
                "download_url": f"{self.base_url}{dl_path}",
            }
            if save_to:
                dest = Path(save_to).expanduser().resolve()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dl = await client.get(dl_path)
                dl.raise_for_status()
                dest.write_bytes(dl.content)
                result["saved_to"] = str(dest)
                result["size_bytes"] = len(dl.content)
            return result

    async def network_request(
        self,
        action: str,
        app_name: str | None = None,
        as_zip: bool = False,
        keys: list[str] | None = None,
    ) -> dict[str, Any]:
        action = action.lower()
        if action not in {"status", "upload", "download", "delete", "progress", "cancel"}:
            raise AppManagerError(f"Unsupported network action: {action}")

        params: list[tuple[str, str]] = []
        if action == "upload":
            if not app_name:
                raise AppManagerError("app_name is required for network upload.")
            params.append(("app", app_name))
            params.append(("zip", "1" if as_zip else "0"))
        elif action in {"delete", "download"}:
            if not keys:
                raise AppManagerError(f"keys list is required for network {action}.")
            for k in keys:
                params.append(("key", k))

        async with self._client(timeout=600.0) as client:
            r = await client.get(f"/network/{action}", params=params)
            if action == "progress":
                return {"action": "progress", "percent": float(r.text.strip() or 0)}
            if action == "cancel":
                return {"action": "cancel", "cancelled": True}

            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)

            if action == "status":
                # Parse CDN file links and keys from network.tpl HTML
                urls = sorted(set(re.findall(r'https://cdn\.soft8soft\.com/[^\s"\'<>]+', r.text)))
                data_keys = sorted(set(re.findall(r'data-key="([^"]+)"', r.text)))
                return {
                    "action": "status",
                    "status_code": r.status_code,
                    "keys_count": len(data_keys),
                    "keys": data_keys[:200],
                    "urls": urls[:200],
                }
            if action == "upload":
                urls = sorted(
                    set(
                        re.findall(
                            r'https://(?:cdn\.soft8soft\.com|v3d\.net)/[^\s"\'<>]+',
                            r.text,
                        )
                    )
                )
                return {
                    "action": "upload",
                    "app_name": app_name,
                    "as_zip": as_zip,
                    "published_urls": urls,
                    "summary": _strip_html(r.text),
                }
            return {"action": action, "summary": _strip_html(r.text)}

    async def asset_store_list(self, query: str = "", category: str = "") -> dict[str, Any]:
        """Fetch official Verge3D Asset Store demos metadata from CDN."""
        pkg = self.config.get_package_info()
        is_preview = "pre" in str(pkg.get("version", ""))
        meta_url = (
            "https://cdn.soft8soft.com/demo_pre/asset_store_meta.json"
            if is_preview
            else "https://cdn.soft8soft.com/demo/asset_store_meta.json"
        )
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.get(meta_url)
            r.raise_for_status()
            raw = r.json()

        # Normalize structure (asset_store_meta.json can be dict or list depending on version)
        demos: list[dict[str, Any]] = []
        if isinstance(raw, list):
            demos = raw
        elif isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict):
                            item_copy = dict(item)
                            item_copy.setdefault("group", k)
                            demos.append(item_copy)
                elif isinstance(v, dict):
                    item_copy = dict(v)
                    item_copy.setdefault("id", k)
                    demos.append(item_copy)

        q = query.strip().lower()
        cat = category.strip().lower()
        filtered: list[dict[str, Any]] = []
        for d in demos:
            blob = json.dumps(d).lower()
            if q and q not in blob:
                continue
            if cat and cat not in blob:
                continue
            filtered.append(d)

        return {
            "source_url": meta_url,
            "total": len(demos),
            "matched": len(filtered),
            "demos": filtered[:100],
        }

    async def asset_store_download(self, demo_url: str) -> dict[str, Any]:
        async with self._client(timeout=600.0) as client:
            r = await client.get("/store/download", params={"demo": demo_url})
            r.raise_for_status()
            err = _extract_dialog_error(r.text)
            if err:
                raise AppManagerError(err)
            return {
                "downloaded": True,
                "demo_url": demo_url,
                "summary": _strip_html(r.text),
            }
