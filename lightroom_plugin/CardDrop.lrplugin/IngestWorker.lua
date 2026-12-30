-- Core queue processor for CardDrop.lrplugin

local LrApplication = import 'LrApplication'
local LrDialogs = import 'LrDialogs'
local LrFileUtils = import 'LrFileUtils'
local LrLogger = import 'LrLogger'
local LrPathUtils = import 'LrPathUtils'

local Json = require 'Json'

local logger = LrLogger('CardDropIngest')
logger:enable('logfile')

local Worker = {}

function Worker.getCardDropHome()
    local home = LrPathUtils.getStandardFilePath('home')
    return LrPathUtils.child(home, '.carddrop')
end

function Worker.getQueueDir()
    return LrPathUtils.child(Worker.getCardDropHome(), 'lr_queue')
end

local function normalizePath(p)
    if not p then return '' end
    local norm = tostring(p):gsub('\\', '/')
    norm = norm:gsub('/+$', '')
    if WIN_ENV then
        norm = norm:lower()
    end
    return norm
end

local function findDevelopPresetByName(targetName)
    if not targetName or targetName == '' then
        return nil
    end
    local wanted = tostring(targetName):lower()
    local folders = LrApplication.developPresetFolders()
    if not folders then return nil end

    for _, folder in ipairs(folders) do
        local ok, presets = pcall(function() return folder:getDevelopPresets() end)
        if ok and presets then
            for _, preset in ipairs(presets) do
                local okName, pname = pcall(function() return preset:getName() end)
                if okName and pname and pname:lower() == wanted then
                    return preset
                end
            end
        end
    end
    return nil
end

local function archiveTicket(ticketPath, queueDir)
    local doneDir = LrPathUtils.child(queueDir, 'done')
    LrFileUtils.createAllDirectories(doneDir)
    local leaf = LrPathUtils.leafName(ticketPath)
    local destPath = LrPathUtils.child(doneDir, leaf)
    if LrFileUtils.exists(destPath) then
        LrFileUtils.delete(destPath)
    end
    LrFileUtils.move(ticketPath, destPath)
end

local function processTicketFile(ticketPath, queueDir)
    local raw = LrFileUtils.readFile(ticketPath)
    if not raw or raw == '' then
        return 0
    end

    local okParse, ticket = pcall(Json.decode, raw)
    if not okParse or type(ticket) ~= 'table' then
        logger:error('Could not decode queue file: ' .. tostring(ticketPath))
        return 0
    end

    local catalog = LrApplication.activeCatalog()
    if not catalog then
        return 0
    end

    local activePath = normalizePath(catalog:getPath())
    local targetPath = normalizePath(ticket.target_catalog)

    -- Only process tickets intended for the currently open catalog (or "*active*")
    if targetPath ~= '*active*' and targetPath ~= '' and activePath ~= targetPath then
        return 0
    end

    local jobs = ticket.jobs or {}
    local totalImported = 0
    local jobNames = {}

    for _, job in ipairs(jobs) do
        local files = job.files or {}
        local presetName = job.develop_preset or ''
        local presetObj = findDevelopPresetByName(presetName)
        local jobName = job.job_name or 'Shoot'
        local colName = job.collection_name or jobName
        local setName = ticket.collection_set_name or 'CardDrop Ingests'
        local importedPhotos = {}

        if #files > 0 then
            catalog:withWriteAccessDo('CardDrop Auto-Ingest: ' .. jobName, function()
                for _, fpath in ipairs(files) do
                    if LrFileUtils.exists(fpath) then
                        local photo = catalog:findPhotoByPath(fpath)
                        if not photo then
                            local okAdd, added = pcall(function()
                                return catalog:addPhoto(fpath)
                            end)
                            if okAdd and added then
                                photo = added
                                totalImported = totalImported + 1
                            end
                        end

                        if photo then
                            importedPhotos[#importedPhotos + 1] = photo
                            if presetObj then
                                local isVid = false
                                pcall(function()
                                    isVid = photo:getRawMetadata('isVideo') == true
                                end)
                                if not isVid then
                                    pcall(function()
                                        photo:applyDevelopPreset(presetObj, _PLUGIN)
                                    end)
                                end
                            end
                        end
                    end
                end

                if ticket.create_collection and #importedPhotos > 0 then
                    local colSet = catalog:createCollectionSet(setName, nil, true)
                    local col = catalog:createCollection(colName, colSet, true)
                    if col then
                        col:addPhotos(importedPhotos)
                    end
                end
            end)

            jobNames[#jobNames + 1] = jobName
        end
    end

    archiveTicket(ticketPath, queueDir)

    if #jobNames > 0 then
        local msg = string.format(
            'CardDrop: Imported %d file(s) -> %s',
            totalImported,
            table.concat(jobNames, ', ')
        )
        logger:info(msg)
        LrDialogs.showBezel(msg, 4)
    end
    return totalImported
end

function Worker.processQueue(showEmptyNotice)
    if _G.CardDropProcessing then
        return 0
    end
    _G.CardDropProcessing = true

    local processedCount = 0
    local ok, err = pcall(function()
        local queueDir = Worker.getQueueDir()
        if not LrFileUtils.exists(queueDir) then
            return
        end

        for filePath in LrFileUtils.files(queueDir) do
            local ext = LrPathUtils.extension(filePath)
            if ext and ext:lower() == 'json' then
                local count = processTicketFile(filePath, queueDir)
                processedCount = processedCount + count
            end
        end
    end)

    _G.CardDropProcessing = false

    if not ok then
        logger:error('CardDrop queue processing error: ' .. tostring(err))
    elseif showEmptyNotice and processedCount == 0 then
        LrDialogs.showBezel('CardDrop: No pending ingest jobs for this catalog.', 2.5)
    end

    return processedCount
end

return Worker
