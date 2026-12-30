-- Background queue watcher launched automatically when Lightroom Classic opens.

local LrTasks = import 'LrTasks'
local Worker = require 'IngestWorker'

_G.CardDropRunning = true

LrTasks.startAsyncTask(function()
    -- Small startup pause so Lightroom finishes initializing the catalog
    LrTasks.sleep(2)
    while _G.CardDropRunning do
        Worker.processQueue(false)
        LrTasks.sleep(2.5)
    end
end)
