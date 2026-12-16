"""
team_manager.py
Team / Read-Only mode & path isolation manager for 3D Block Library plugin.
Pure Python stdlib (zero external packages, zero hardcoded paths).

When Team Mode is enabled (team_config.json) and the current hostname is not
in admin_hosts (or BLOCK_LIB_READ_ONLY=1 / force_read_only=True is active),
the plugin runs in READ_ONLY_TEAM mode and routes personal settings, personal
favorites/collections, and temp extraction caches to %LOCALAPPDATA%\\3DBlockLibrary\\
so multiple artists on a shared LAN/NAS folder never conflict.
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

TEAM_CONFIG_FILENAME = "team_config.json"
SHARED_COLLECTIONS_FILENAME = "shared_collections.json"
LOCAL_APP_DIR_NAME = "3DBlockLibrary"
ENV_FORCE_READ_ONLY = "BLOCK_LIB_READ_ONLY"
DRIVE_REMOTE = 4

DEFAULT_TEAM_CONFIG: Dict[str, object] = {
    "team_mode_enabled": False,
    "admin_hosts": [],
    "allow_cloud_tab_for_team": False,
    "allow_ai_search_for_team": True,
}


def get_current_hostname() -> str:
    try:
        return socket.gethostname().strip()
    except Exception:
        return ""


def get_local_user_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if base:
        return Path(base) / LOCAL_APP_DIR_NAME
    return Path.home() / "AppData" / "Local" / LOCAL_APP_DIR_NAME


def is_network_path(path: Path | str) -> bool:
    """Detect UNC network paths (\\\\server\\share) or Windows mapped network drives."""
    raw = str(path or "").strip()
    if not raw:
        return False
    if raw.startswith("\\\\") or raw.startswith("//"):
        return True
    if os.name == "nt":
        try:
            norm = raw.replace("/", "\\")
            if len(norm) >= 2 and norm[1] == ":":
                drive_root = norm[:2] + "\\"
                dtype = ctypes.windll.kernel32.GetDriveTypeW(drive_root)
                return int(dtype) == DRIVE_REMOTE
        except Exception:
            return False
    return False


def load_team_config(plugin_dir: Path) -> dict:
    """Read team_config.json if present; never creates the file on disk."""
    cfg = {
        "team_mode_enabled": bool(DEFAULT_TEAM_CONFIG["team_mode_enabled"]),
        "admin_hosts": list(DEFAULT_TEAM_CONFIG["admin_hosts"]),  # type: ignore[arg-type]
        "allow_cloud_tab_for_team": bool(DEFAULT_TEAM_CONFIG["allow_cloud_tab_for_team"]),
        "allow_ai_search_for_team": bool(DEFAULT_TEAM_CONFIG["allow_ai_search_for_team"]),
    }
    cfg_path = Path(plugin_dir) / TEAM_CONFIG_FILENAME
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                if "team_mode_enabled" in loaded:
                    cfg["team_mode_enabled"] = bool(loaded["team_mode_enabled"])
                if isinstance(loaded.get("admin_hosts"), list):
                    cfg["admin_hosts"] = _clean_host_list(loaded["admin_hosts"])
                if "allow_cloud_tab_for_team" in loaded:
                    cfg["allow_cloud_tab_for_team"] = bool(loaded["allow_cloud_tab_for_team"])
                if "allow_ai_search_for_team" in loaded:
                    cfg["allow_ai_search_for_team"] = bool(loaded["allow_ai_search_for_team"])
        except Exception:
            pass
    return cfg


def _clean_host_list(hosts: List[object]) -> List[str]:
    out: List[str] = []
    seen = set()
    for item in hosts:
        h = str(item or "").strip()
        if not h:
            continue
        low = h.lower()
        if low not in seen:
            seen.add(low)
            out.append(h)
    return out


def save_team_config(plugin_dir: Path, cfg: dict) -> Path:
    """Persist team_config.json atomically inside plugin_dir."""
    plugin_path = Path(plugin_dir)
    plugin_path.mkdir(parents=True, exist_ok=True)
    hosts = _clean_host_list(list(cfg.get("admin_hosts") or []))
    enabled = bool(cfg.get("team_mode_enabled", False))
    if enabled and not hosts:
        cur = get_current_hostname()
        if cur:
            hosts.append(cur)

    payload = {
        "schema_version": 1,
        "team_mode_enabled": enabled,
        "admin_hosts": hosts,
        "allow_cloud_tab_for_team": bool(cfg.get("allow_cloud_tab_for_team", False)),
        "allow_ai_search_for_team": bool(cfg.get("allow_ai_search_for_team", True)),
    }
    dst = plugin_path / TEAM_CONFIG_FILENAME
    tmp = dst.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(dst))
    return dst


@dataclass(frozen=True)
class TeamContext:
    plugin_dir: Path
    hostname: str
    team_mode_enabled: bool
    is_admin: bool
    is_read_only: bool
    allow_cloud_tab: bool
    allow_ai_search: bool
    admin_hosts: List[str]
    settings_path: Path
    personal_collections_path: Path
    shared_collections_path: Path
    local_user_dir: Path

    def resolve_extracted_cache_root(self, library_root: Path) -> Path:
        """Route extraction cache to fast local %LOCALAPPDATA% for Team users or UNC/mapped network drives."""
        if self.is_read_only or is_network_path(library_root):
            return self.local_user_dir / "_extracted_cache"
        return Path(library_root) / "_extracted_cache"


def _has_local_force_read_only(local_user_dir: Path) -> bool:
    override_file = local_user_dir / "local_override.json"
    if not override_file.is_file():
        return False
    try:
        data = json.loads(override_file.read_text(encoding="utf-8"))
        return bool(isinstance(data, dict) and data.get("force_read_only", False))
    except Exception:
        return False


def resolve_team_context(
    plugin_dir: Path,
    force_read_only: bool = False,
    hostname_override: Optional[str] = None,
    local_user_dir_override: Optional[Path] = None,
) -> TeamContext:
    """Resolve Admin vs READ_ONLY_TEAM permissions and storage paths."""
    p_dir = Path(plugin_dir)
    cfg = load_team_config(p_dir)
    local_dir = Path(local_user_dir_override) if local_user_dir_override else get_local_user_data_dir()
    host = (hostname_override if hostname_override is not None else get_current_hostname()).strip()

    admin_hosts = list(cfg.get("admin_hosts") or [])
    admin_hosts_lower = {h.strip().lower() for h in admin_hosts if h.strip()}
    team_enabled = bool(cfg.get("team_mode_enabled", False))

    env_ro = os.environ.get(ENV_FORCE_READ_ONLY, "").strip().lower() in ("1", "true", "yes")
    local_ro = _has_local_force_read_only(local_dir)

    if force_read_only or env_ro or local_ro:
        is_read_only = True
        is_admin = False
    elif team_enabled:
        is_admin = bool(host and host.lower() in admin_hosts_lower)
        is_read_only = not is_admin
    else:
        is_admin = True
        is_read_only = False

    if is_read_only:
        settings_path = local_dir / "settings.json"
        personal_collections_path = local_dir / "collections.json"
        allow_cloud_tab = bool(cfg.get("allow_cloud_tab_for_team", False))
        allow_ai_search = bool(cfg.get("allow_ai_search_for_team", True))
    else:
        settings_path = p_dir / "settings.json"
        personal_collections_path = p_dir / "collections.json"
        allow_cloud_tab = True
        allow_ai_search = True

    shared_collections_path = p_dir / SHARED_COLLECTIONS_FILENAME

    return TeamContext(
        plugin_dir=p_dir,
        hostname=host,
        team_mode_enabled=team_enabled,
        is_admin=is_admin,
        is_read_only=is_read_only,
        allow_cloud_tab=allow_cloud_tab,
        allow_ai_search=allow_ai_search,
        admin_hosts=admin_hosts,
        settings_path=settings_path,
        personal_collections_path=personal_collections_path,
        shared_collections_path=shared_collections_path,
        local_user_dir=local_dir,
    )


def generate_team_client_script(plugin_dir: Path) -> Path:
    """
    Generate _max_plugin\\install_team_client.ms for designer workstations.
    Detects its own shared folder dynamically at runtime and launches in READ_ONLY_TEAM
    without copying any files locally.
    """
    p_dir = Path(plugin_dir)
    p_dir.mkdir(parents=True, exist_ok=True)
    out_path = p_dir / "install_team_client.ms"

    ms_content = r"""/*
    install_team_client.ms
    One-click Drag & Drop Installer for Atrium (Team Read-Only Client).
    Drop directly onto any designer's 3ds Max viewport from the shared _max_plugin folder.
    Runs directly from the shared network/folder without copying files locally.
*/

(
    local thisFile = getThisScriptFilename()
    local pluginDir = if (thisFile != undefined and thisFile != "") then (getFilenamePath thisFile) else (getSavePath caption:"Select the shared _max_plugin folder")
    if (pluginDir == undefined or pluginDir == "") then (
        messageBox "Installation cancelled: shared _max_plugin folder was not selected." title:"Atrium (Team)"
    ) else (
        -- Normalize path slashes for safe Python embedding (preserves UNC //server/share/)
        local pyPluginDir = substituteString pluginDir "\\" "/"
        if (pyPluginDir.count > 0 and pyPluginDir[pyPluginDir.count] == "/") do (
            pyPluginDir = substring pyPluginDir 1 (pyPluginDir.count - 1)
        )

        local macroCode = ""
        macroCode += "macroScript AtriumTeamBrowser\n"
        macroCode += "    category:\"Atrium\"\n"
        macroCode += "    toolTip:\"Open Atrium (Team Read-Only)\"\n"
        macroCode += "    buttonText:\"Atrium (Team)\"\n"
        macroCode += "(\n"
        macroCode += "    on execute do (\n"
        macroCode += "        local pyCode = \"import os, sys\\n\"\n"
        macroCode += "        pyCode += \"os.environ['BLOCK_LIB_READ_ONLY'] = '1'\\n\"\n"
        macroCode += "        pyCode += \"p = r'" + pyPluginDir + "'\\n\"\n"
        macroCode += "        pyCode += \"if p not in sys.path: sys.path.insert(0, p)\\n\"\n"
        macroCode += "        pyCode += \"import library_browser\\n\"\n"
        macroCode += "        pyCode += \"library_browser.launch_in_max(force_read_only=True)\\n\"\n"
        macroCode += "        python.Execute pyCode\n"
        macroCode += "    )\n"
        macroCode += ")\n"

        local userMacrosDir = getDir #userMacros
        local mcrPath = pathConfig.appendPath userMacrosDir "Atrium-AtriumTeamBrowser.mcr"
        local fh = createFile mcrPath
        if fh != undefined then (
            format "%" macroCode to:fh
            close fh
            fileIn mcrPath
        ) else (
            execute macroCode
        )

        try (
            local mainMenu = menuMan.getMainMenuBar()
            if mainMenu != undefined do (
                local menuTitle = "Atrium"
                local subMenu = menuMan.findMenu menuTitle
                if subMenu == undefined do (
                    subMenu = menuMan.createMenu menuTitle
                    local subItem = menuMan.createSubMenuItem menuTitle subMenu
                    mainMenu.addItem subItem -1
                )
                local hasItem = false
                for i = 1 to subMenu.numItems() do (
                    local itm = subMenu.getItem i
                    if (itm.getTitle()) == "Atrium (Team)" do hasItem = true
                )
                if not hasItem do (
                    local actItem = menuMan.createActionItem "AtriumTeamBrowser" "Atrium"
                    if actItem != undefined do (
                        actItem.setTitle "Atrium (Team)"
                        actItem.setUseCustomTitle true
                        subMenu.addItem actItem -1
                    )
                )
                menuMan.updateMenuBar()
            )
        ) catch ()

        try (
            macros.run "Atrium" "AtriumTeamBrowser"
        ) catch (
            messageBox ("Installed Atrium (Team) MacroScript, but failed to launch:\n" + getCurrentException()) title:"Atrium (Team)"
        )

        messageBox ("Atrium (Team) installed successfully!\n\n" +
            "Category: \"Atrium\" -> \"Atrium (Team)\"\n" +
            "Personal favorites and temp extraction caches stay local to this workstation.") title:"Atrium (Team) Installed"
    )
)
"""
    tmp = out_path.with_suffix(".tmp.ms")
    tmp.write_text(ms_content.lstrip("\n"), encoding="utf-8")
    os.replace(str(tmp), str(out_path))
    return out_path
