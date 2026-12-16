========================================================================
  Atrium — Studio Asset Browser for 3ds Max (Portable Studio Edition)
  Complete English User & Deployment Guide
========================================================================

Supported 3ds Max Versions: 2022 - 2026+ (PySide2 & PySide6 auto-detected)

------------------------------------------------------------------------
  1. Quick Start Installation (5 Simple Steps)
------------------------------------------------------------------------

1) Extract into your Library Folder:
   - Place the "_max_plugin" folder inside your desired root folder, e.g.:
     D:\My3DBlocks\_max_plugin\
   - On first launch, the plugin automatically creates the 23 block categories
     (01A_Sofas_Sectionals .. 10_Full_Scenes), asset folders (11_IES, 12_HDRI,
     13_Materials with 10 material subfolders), and clean empty index/config files.

2) Install inside 3ds Max:
   - Drag and drop "install_library_plugin.ms" directly into the 3ds Max viewport
     (or use Scripting -> Run Script...).
   - You can also bind "Atrium" under Category "Atrium" to any toolbar
     via Customize -> Customize User Interface -> Toolbars.

3) Add Assets & Sync:
   - Place block archives (.rar/.zip/.7z) with matching preview images or .max folders into
     01A..10, .ies files into 11_IES, .hdr/.exr files into 12_HDRI, and .mat libraries or
     PBR folders into 13_Materials category subfolders.
   - Click "Sync Folders" in the header bar. (Install 7-Zip or WinRAR for .rar/.7z blocks.)

4) (Optional) Enable Telegram Cloud & Cross-Channel Deduplication:
   - Install system Python 3.10 - 3.12 if not already installed.
   - Double-click "setup_telegram.bat" to create _tg_venv and install Telethon + Pillow.
   - Open Sync Telegram -> Telegram Settings... -> enter API ID & API Hash from
     https://my.telegram.org -> Login.

5) (Optional) Enable Offline AI Semantic, Image & Color Search:
   - Double-click "setup_ai_search.bat" to create _ai_venv (PyTorch + OpenCLIP with GPU/CPU fallback).
   - Inside 3ds Max plugin Settings, click "Rebuild / Update AI Visual & Color Index".
   - Toggle "AI Search" for natural prompts, or Drag & Drop / Ctrl+V any image to search.

------------------------------------------------------------------------
  2. Safe Upgrade Over an Existing Installation
------------------------------------------------------------------------
- Extract "_max_plugin" over your existing "_max_plugin" folder and allow replacing code files.
- This release package contains ZERO user data files, so your existing setup is untouched:
  (settings.json, collections.json, shared_collections.json, tg_config.json, telegram.session,
   team_config.json, library_index.json, assets_index.json, _tg_venv, _ai_venv, and caches).
- Note when upgrading from an older release prior to Cross-Channel Deduplication:
  run "setup_telegram.bat" once so Pillow is installed into _tg_venv.

------------------------------------------------------------------------
  3. Team / Shared LAN Mode Workflow
------------------------------------------------------------------------
Share one central library over your office network (NAS / Server) safely across designers:

A) Admin / Lead PC Setup:
1) Share the root library folder on the network (e.g. \\NAS\3DBlocks\) with Read-Only NTFS/Share
   permissions for designers and Read/Write for Admin only (recommended).
2) Open Settings -> Team Mode tab, and check "Enable Team / Read-Only Mode".
3) Click "Add Current PC" to register your workstation hostname in Admin Hosts.
4) Configure optional Team workstation permissions:
   - Allow Cloud (Telegram) tab: disabled by default to protect your private Telegram session.
   - Allow Read-Only AI Search: enabled by default (read-only CLIP & color palette filter).
5) Click "Save Settings", then click "Generate Team Client Script (install_team_client.ms)".
6) To curate office-wide project lists visible to everyone, click "+ Team" under
   PROJECT COLLECTIONS or right-click any block -> "Add to Shared Office Collection...".

B) Designer / Team Workstation Setup:
1) On each designer PC, open the shared \\Server\3DBlocks\_max_plugin\ folder (or mapped drive)
   and drag & drop "install_team_client.ms" directly into 3ds Max (zero files need to be copied).
2) The plugin launches in "TEAM • READ-ONLY" mode: Sync, Delete, Move, Edit Tags, Telegram,
   and destructive Maintenance tools are hidden automatically.
3) Each designer's settings, personal favorites/collections, and temp extraction cache
   (_extracted_cache) are isolated locally on their fast SSD (%LOCALAPPDATA%\3DBlockLibrary\),
   preventing multi-user file conflicts and avoiding slow extraction over the network.
4) Designers keep full production tools: all 23 categories + IES/HDRI/Materials, text & color
   search, Merge, Replace Selected (with full Ctrl+Z), Smart Place, Material Convert & Auto-Proxy,
   Personal Favorites, and browsing / exporting Moodboards from Shared Office Collections [TEAM].

------------------------------------------------------------------------
  4. Storage & Maintenance (Studio Admin)
------------------------------------------------------------------------
- Open Settings -> Storage & Maintenance tab:
  * Audit 6 storage/cache categories (Temp Extraction, Orphaned Thumbnails, Orphaned
    Telegram Previews, Auto-Proxy Cache, Old Backups/Undo Logs, and Trash Folder).
  * Click "Quick Safe Cleanup (Temp + Orphans)" to reclaim space without touching Trash
    or original assets.
  * Run Library Doctor ("Run Health Check" & "Auto-Repair Index") to verify and clean
    broken index/preview references with automatic timestamped backups created first.
