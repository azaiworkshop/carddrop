-- Manual menu trigger: Library > Plug-in Extras > CardDrop: Run Pending Ingest Now

local LrTasks = import 'LrTasks'
local Worker = require 'IngestWorker'

LrTasks.startAsyncTask(function()
    Worker.processQueue(true)
end)
