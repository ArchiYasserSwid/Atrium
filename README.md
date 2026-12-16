![Atrium](screenshots/atrium_banner.png)

# Atrium — 3ds Max Studio Asset Browser

**Atrium** is a dockable, portable asset browser plugin for **Autodesk 3ds Max (2022–2026+)** with automatic **PySide2 / PySide6** compatibility and an **Architectural Dark Slate & Warm Sand** studio UI.

## Key Features
- **Complete Studio Organization**: 23 curated 3D block categories (`01A_Sofas_Sectionals` .. `10_Full_Scenes`) plus dedicated **IES Lights** (`11_IES`), **360° HDRI** (`12_HDRI`), and **Materials** (`13_Materials` with 10 PBR/Material subcategories).
- **Smart Merge & Scene Sanitizer**: Extracts `.rar` / `.7z` / `.zip` caches via 7-Zip/WinRAR/zipfile, auto-links map paths, converts materials to the active renderer (Corona / V-Ray), creates Auto-Proxy (`.cgeo` / `.vrmesh`), sets Bottom-Center Pivot, cleans stray lights/cameras, supports **Smart Place**, and **Replace Selected** with full `Ctrl+Z` undo.
- **Offline CLIP AI Search & Color Palette**: Optional isolated `_ai_venv` for natural-language semantic search, drag-and-drop / clipboard image search, auto-tagging, visual duplicate detection, and architectural color filtering.
- **Telegram Cloud & Cross-Channel Dedup**: Optional isolated `_tg_venv` with incremental channel sync, backfill history, targeted IES/HDRI/Material search, and 3-layer visual + metadata deduplication.
- **Team / Read-Only LAN Mode & Storage Maintenance**: Safe multi-user studio sharing (`Settings -> Team Mode`) isolating designer settings/collections/temp caches to `%LOCALAPPDATA%\3DBlockLibrary\`, plus Shared Office Collections, Moodboard PNG/PDF export, Storage Audit, and Library Doctor health checks.

## Screenshots

### Blocks Browser, Merge Options & Inspector
![Atrium Main Blocks Browser](screenshots/01_blocks_browser.png)

### Architectural Color Palette Filter & Offline CLIP AI Search
![Color Palette Filter and AI Search](screenshots/02_color_palette_ai.png)

### IES Photometric Lights
![IES Photometric Lights Tab](screenshots/03_ies_lights.png)

### 360° HDRI Environments & Live Rotation / Exposure Controls
![HDRI Environments Tab](screenshots/04_hdri_environments.png)

### Materials & PBR Library (10 Categories)
![Materials and PBR Tab](screenshots/05_materials_pbr.png)

### Team / Read-Only Mode & Studio Maintenance
![Atrium Team Read-Only Mode](screenshots/06_team_readonly_mode.png)

| Team Mode Settings (LAN Admin & Client Script) | Storage & Cache Audit + Library Doctor |
| --- | --- |
| ![Settings Team Mode](screenshots/07_settings_team_mode.png) | ![Settings Storage and Maintenance](screenshots/08_settings_maintenance.png) |

## Quick Start (5 Steps)
1. Place this folder inside your library root (e.g. `D:\My3DBlocks\_max_plugin\`). On first launch, Atrium automatically creates the category folders and clean empty index/config files.
2. Drag and drop `install_library_plugin.ms` into the 3ds Max viewport (or run via `Scripting -> Run Script...`).
3. Add blocks/assets and click **Sync Folders** in the header bar.
4. *(Optional)* Run `setup_telegram.bat` to install `_tg_venv` for Telegram Cloud & Auto-Inbox sync.
5. *(Optional)* Run `setup_ai_search.bat` to install `_ai_venv` for Offline CLIP semantic & image search.

## Login & Setup / طريقة تسجيل الدخول والربط

> **Local Library Note:** Browsing local Blocks, IES, HDRI, Materials, and Offline AI Search requires **no login**. Login is only required for the optional **Telegram Cloud & Auto-Inbox** sync.

### English — Telegram Cloud Login (5 Steps)
1. Run `_max_plugin\setup_telegram.bat` once to install the isolated `_tg_venv` environment.
2. Get your personal `API ID` and `API Hash` from [my.telegram.org](https://my.telegram.org) → **API development tools** (Create new application if needed).
3. Inside **Atrium**, open **Sync Telegram → Telegram Settings**, enter your `API ID`, `API Hash`, and target channels, then click **Save**.
4. Click **Login to Telegram (Terminal)**, then enter your phone number (with country code, e.g. `+971...`), the verification code sent to your Telegram app, and your 2FA password (if enabled).
5. Once `[OK] Session saved` appears in the terminal, close it and click **Refresh Status** (then **OK**).

> **Privacy:** Your login session (`telegram.session`) and keys (`tg_config.json`) are saved **locally on your computer only** inside `_max_plugin\` and are never uploaded or shared with any external server.

---

### العربية — طريقة تسجيل الدخول والربط (5 خطوات)
> **ملاحظة:** المكتبة المحلية (البلوكات، IES، HDRI، الخامات، والبحث بالذكاء الاصطناعي) تعمل **بدون أي تسجيل دخول**. تسجيل الدخول مطلوب فقط لتفعيل ميزة **تيليغرام السحابي (Telegram Cloud)**.

1. شغّل الملف `_max_plugin\setup_telegram.bat` مرة واحدة لتثبيت بيئة تيليغرام المعزولة `_tg_venv`.
2. احصل على `API ID` و `API Hash` لحسابك من موقع [my.telegram.org](https://my.telegram.org) ← **API development tools**.
3. داخل **Atrium**، افتح **Sync Telegram ← Telegram Settings**، وأدخل `API ID` و `API Hash` وأسماء/روابط القنوات المطلوبة ثم اضغط **Save**.
4. اضغط **Login to Telegram (Terminal)**، ثم أدخل رقم هاتفك (مع رمز الدولة مثل `+963...` أو `+971...`)، ثم رمز التحقق الذي يصلك على تطبيق تيليغرام، وكلمة مرور التحقق بخطوتين (إن وُجدت).
5. عند ظهور رسالة `[OK] Session saved` في الطرفية، أغلقها واضغط **Refresh Status** ثم **OK** للبدء بالمزامنة.

> **الخصوصية:** ملف الجلسة (`telegram.session`) وملف الإعدادات (`tg_config.json`) يُحفظان **محلياً على جهازك فقط** داخل مجلد `_max_plugin\` ولا يتم إرسالهما أو مشاركتهما مع أي خادم خارجي.

Full guides are included in [README_EN.txt](README_EN.txt) and [README_AR.txt](README_AR.txt).
