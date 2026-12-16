/*
    install_library_plugin.ms
    One-click Drag & Drop Installer for Atrium (3ds Max Studio Asset Browser).
    Supports 3ds Max 2022-2026+ (PySide2 & PySide6).
*/

(
    local thisFile = getThisScriptFilename()
    local pluginDir = if (thisFile != undefined and thisFile != "") then (getFilenamePath thisFile) else (getSavePath caption:"Select the _max_plugin folder")
    if (pluginDir == undefined or pluginDir == "") then (
        messageBox "Installation cancelled: _max_plugin folder was not selected." title:"Atrium"
    ) else (
        -- Normalize path slashes for safe Python embedding
        local pyPluginDir = substituteString pluginDir "\\" "/"
        if (pyPluginDir.count > 0 and pyPluginDir[pyPluginDir.count] == "/") do (
            pyPluginDir = substring pyPluginDir 1 (pyPluginDir.count - 1)
        )

        -- Build MacroScript source and persist to #userMacros so it survives Max restarts
        local macroCode = ""
        macroCode += "macroScript AtriumBrowser\n"
        macroCode += "    category:\"Atrium\"\n"
        macroCode += "    toolTip:\"Open Atrium Studio Asset Browser\"\n"
        macroCode += "    buttonText:\"Atrium\"\n"
        macroCode += "(\n"
        macroCode += "    on execute do (\n"
        macroCode += "        local pyCode = \"import sys\\n\"\n"
        macroCode += "        pyCode += \"p = r'" + pyPluginDir + "'\\n\"\n"
        macroCode += "        pyCode += \"if p not in sys.path: sys.path.insert(0, p)\\n\"\n"
        macroCode += "        pyCode += \"import library_browser\\n\"\n"
        macroCode += "        pyCode += \"library_browser.launch_in_max()\\n\"\n"
        macroCode += "        python.Execute pyCode\n"
        macroCode += "    )\n"
        macroCode += ")\n"

        local userMacrosDir = getDir #userMacros
        local mcrPath = pathConfig.appendPath userMacrosDir "Atrium-AtriumBrowser.mcr"
        local fh = createFile mcrPath
        if fh != undefined then (
            format "%" macroCode to:fh
            close fh
            fileIn mcrPath
        ) else (
            execute macroCode
        )

        -- Optionally register a classic menu item in 3ds Max <=2024 (safely guarded for 2025+)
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
                    if (itm.getTitle()) == "Atrium" do hasItem = true
                )
                if not hasItem do (
                    local actItem = menuMan.createActionItem "AtriumBrowser" "Atrium"
                    if actItem != undefined do (
                        actItem.setTitle "Atrium"
                        actItem.setUseCustomTitle true
                        subMenu.addItem actItem -1
                    )
                )
                menuMan.updateMenuBar()
            )
        ) catch ()

        -- Launch immediately so user sees Atrium right after drag & drop
        try (
            macros.run "Atrium" "AtriumBrowser"
        ) catch (
            messageBox ("Installed Atrium MacroScript, but failed to launch:\n" + getCurrentException()) title:"Atrium"
        )

        messageBox ("Atrium installed successfully!\n\n" +
            "Category: \"Atrium\" -> \"Atrium\"\n" +
            "You can also add it to any toolbar via Customize -> Customize User Interface -> Toolbars.") title:"Atrium Installed"
    )
)
