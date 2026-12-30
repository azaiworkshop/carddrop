-- Export exact installed Develop Preset names to ~/.carddrop/available_presets.json
-- so the photographer or AI onboarding wizard can pick exact names with zero typos.

local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrFileUtils = import 'LrFileUtils'
local LrPathUtils = import 'LrPathUtils'
local LrTasks = import 'LrTasks'

local Json = require 'Json'
local Worker = require 'IngestWorker'

LrTasks.startAsyncTask(function()
    local names = {}
    local folders = LrApplication.developPresetFolders() or {}
    for _, folder in ipairs(folders) do
        local ok, presets = pcall(function() return folder:getDevelopPresets() end)
        if ok and presets then
            for _, preset in ipairs(presets) do
                local okName, pname = pcall(function() return preset:getName() end)
                if okName and pname and pname ~= '' then
                    names[#names + 1] = pname
                end
            end
        end
    end

    table.sort(names)

    local homeDir = Worker.getCardDropHome()
    LrFileUtils.createAllDirectories(homeDir)
    local outPath = LrPathUtils.child(homeDir, 'available_presets.json')

    local fh = io.open(outPath, 'w')
    if fh then
        fh:write(Json.encodeStringArray(names))
        fh:close()
        LrDialogs.message(
            'CardDrop: Presets Exported',
            string.format('Saved %d Develop Preset name(s) to:\n%s', #names, outPath),
            'info'
        )
    else
        LrDialogs.message(
            'CardDrop: Export Failed',
            'Could not write preset list to: ' .. tostring(outPath),
            'critical'
        )
    end
end)
