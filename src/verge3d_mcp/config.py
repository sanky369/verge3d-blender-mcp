"""Auto-discovery and configuration for Verge3D and Blender installations."""

from __future__ import annotations

import json
import os
import platform
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any


FLAVOR_PORTS: dict[str, int] = {
    "BLENDER": 8668,
    "MAX": 8669,
    "MAYA": 8670,
    "ALL": 8668,
}


@dataclass
class Verge3DConfig:
    """Resolved paths and connection parameters for Verge3D and Blender."""

    flavor: str
    app_manager_host: str
    app_manager_port: int
    verge3d_root: Path | None
    config_dir: Path
    apps_dir: Path | None
    blender_executable: Path | None
    blender_bridge_host: str
    blender_bridge_port: int
    http_timeout: float = 60.0

    @property
    def app_manager_url(self) -> str:
        return f"http://{self.app_manager_host}:{self.app_manager_port}"

    @property
    def product_name(self) -> str:
        if self.flavor == "ALL":
            return "Verge3D Ultimate"
        return f"Verge3D for {self.flavor.title()}"

    @property
    def settings_json_path(self) -> Path:
        return self.config_dir / "settings.json"

    def read_settings_json(self) -> dict[str, Any]:
        if self.settings_json_path.is_file():
            try:
                return json.loads(self.settings_json_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {}
        return {}

    def resolve_apps_dir(self) -> Path:
        """Resolve the active applications directory (respecting live settings.json)."""
        env_dir = os.environ.get("VERGE3D_APPS_DIR")
        if env_dir:
            p = Path(env_dir).expanduser().resolve()
            if p.is_dir():
                return p

        settings = self.read_settings_json()
        ext_dir = settings.get("extAppsDirectory")
        if ext_dir:
            p = Path(ext_dir).expanduser()
            if p.is_absolute() and p.is_dir():
                return p.resolve()

        if self.apps_dir and self.apps_dir.is_dir():
            return self.apps_dir.resolve()

        if self.verge3d_root:
            fallback = self.verge3d_root / "applications"
            if fallback.is_dir():
                return fallback.resolve()

        default_docs = _get_documents_dir() / "verge3d_apps"
        default_docs.mkdir(parents=True, exist_ok=True)
        return default_docs.resolve()

    def get_toktx_path(self) -> Path | None:
        if not self.verge3d_root:
            return None
        sys_name = platform.system().lower()
        mach = platform.machine().lower()
        if sys_name == "windows":
            bin_dir = "windows_amd64"
            exe = "toktx.exe"
        elif sys_name == "darwin":
            bin_dir = "macos_arm64" if "arm" in mach or "aarch64" in mach else "macos_x86_64"
            exe = "toktx"
        else:
            bin_dir = "linux_arm64" if "aarch64" in mach else "linux_x86_64"
            exe = "toktx"

        candidate = self.verge3d_root / "ktx" / bin_dir / exe
        if candidate.is_file():
            return candidate
        # Fallback search inside ktx/
        ktx_root = self.verge3d_root / "ktx"
        if ktx_root.is_dir():
            for match in ktx_root.rglob("toktx*"):
                if match.is_file():
                    return match
        return None

    def get_verge3d_python(self) -> Path | None:
        if not self.verge3d_root:
            return None
        sys_name = platform.system()
        if sys_name == "Windows":
            for name in ("pythonw.exe", "python.exe"):
                p = self.verge3d_root / "python" / "windows" / name
                if p.is_file():
                    return p
        elif sys_name == "Darwin":
            p = self.verge3d_root / "python" / "macos" / "bin" / "python"
            if p.is_file():
                return p
        found = shutil.which("python3") or shutil.which("python")
        return Path(found) if found else None

    def get_package_info(self) -> dict[str, Any]:
        if self.verge3d_root:
            pkg = self.verge3d_root / "package.json"
            if pkg.is_file():
                try:
                    return json.loads(pkg.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    pass
        return {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "flavor": self.flavor,
            "product_name": self.product_name,
            "app_manager_url": self.app_manager_url,
            "verge3d_root": str(self.verge3d_root) if self.verge3d_root else None,
            "config_dir": str(self.config_dir),
            "apps_dir": str(self.resolve_apps_dir()),
            "blender_executable": str(self.blender_executable) if self.blender_executable else None,
            "blender_bridge": f"{self.blender_bridge_host}:{self.blender_bridge_port}",
            "toktx_path": str(self.get_toktx_path()) if self.get_toktx_path() else None,
            "package_info": self.get_package_info(),
        }


def _get_documents_dir() -> Path:
    home = Path.home()
    if home.name == "Documents":
        return home
    return home / "Documents"


def _get_config_dir(flavor: str) -> Path:
    product_name = "Verge3D Ultimate" if flavor == "ALL" else f"Verge3D for {flavor.title()}"
    sys_name = platform.system()
    if sys_name == "Windows":
        return Path.home() / "AppData" / "Roaming" / "Soft8Soft" / product_name
    if sys_name == "Darwin":
        return Path.home() / "Library" / "Application Support" / product_name
    return Path.home() / ".config" / product_name.lower().replace(" ", "_")


def _discover_verge3d_root(flavor: str) -> Path | None:
    env_root = os.environ.get("VERGE3D_ROOT")
    if env_root:
        p = Path(env_root).expanduser().resolve()
        if (p / "manager" / "server.py").is_file():
            return p

    sys_name = platform.system()
    suffix = flavor.lower() if flavor != "ALL" else "ultimate"
    candidates: list[Path] = []

    if sys_name == "Windows":
        prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        candidates.extend([
            prog / f"Verge3D_for_{flavor.title()}",
            prog / "Verge3D_for_Blender",
            prog / "Verge3D_Ultimate",
            prog / "Verge3D_for_3ds_Max",
            prog / "Verge3D_for_Maya",
            Path.home() / f"verge3d_{suffix}",
            Path.home() / "verge3d_blender",
        ])
    elif sys_name == "Darwin":
        candidates.extend([
            Path("/Applications") / f"verge3d_{suffix}",
            Path("/Applications") / "verge3d_blender",
            Path.home() / f"verge3d_{suffix}",
            Path.home() / "verge3d_blender",
        ])
    else:
        candidates.extend([
            Path.home() / f"verge3d_{suffix}",
            Path.home() / "verge3d_blender",
            Path("/opt") / f"verge3d_{suffix}",
            Path("/opt") / "verge3d_blender",
        ])

    for c in candidates:
        if (c / "manager" / "server.py").is_file():
            return c.resolve()
    return None


def _discover_blender() -> Path | None:
    env_bl = os.environ.get("BLENDER_EXECUTABLE") or os.environ.get("VERGE3D_BLENDER_EXECUTABLE")
    if env_bl:
        p = Path(env_bl).expanduser()
        if p.is_file():
            return p.resolve()

    on_path = shutil.which("blender")
    if on_path:
        return Path(on_path).resolve()

    sys_name = platform.system()
    if sys_name == "Windows":
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation"
        if base.is_dir():
            # Pick highest installed Blender version
            exes = sorted(base.glob("Blender */blender.exe"), reverse=True)
            if exes:
                return exes[0].resolve()
    elif sys_name == "Darwin":
        mac_exe = Path("/Applications/Blender.app/Contents/MacOS/Blender")
        if mac_exe.is_file():
            return mac_exe.resolve()
    else:
        for candidate in ("/usr/bin/blender", "/snap/bin/blender", "/usr/local/bin/blender"):
            p = Path(candidate)
            if p.is_file():
                return p.resolve()

    return None


def load_config() -> Verge3DConfig:
    """Build a Verge3DConfig using environment variables and automatic OS discovery."""
    flavor = os.environ.get("VERGE3D_FLAVOR", "BLENDER").upper()
    if flavor not in FLAVOR_PORTS:
        flavor = "BLENDER"

    host = os.environ.get("VERGE3D_HOST", "127.0.0.1")
    port = int(os.environ.get("VERGE3D_PORT", str(FLAVOR_PORTS[flavor])))

    verge3d_root = _discover_verge3d_root(flavor)
    config_dir = _get_config_dir(flavor)
    blender_exe = _discover_blender()

    bridge_host = os.environ.get("VERGE3D_BLENDER_BRIDGE_HOST", "127.0.0.1")
    bridge_port = int(os.environ.get("VERGE3D_BLENDER_BRIDGE_PORT", "9877"))
    timeout = float(os.environ.get("VERGE3D_HTTP_TIMEOUT", "60"))

    cfg = Verge3DConfig(
        flavor=flavor,
        app_manager_host=host,
        app_manager_port=port,
        verge3d_root=verge3d_root,
        config_dir=config_dir,
        apps_dir=None,
        blender_executable=blender_exe,
        blender_bridge_host=bridge_host,
        blender_bridge_port=bridge_port,
        http_timeout=timeout,
    )
    cfg.apps_dir = cfg.resolve_apps_dir()
    return cfg
