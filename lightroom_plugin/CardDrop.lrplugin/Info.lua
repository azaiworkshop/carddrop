-- CardDrop Auto-Ingest Plugin for Adobe Lightroom Classic
-- Licensed under PolyForm Small Business License 1.0.0 (PolyForm-Small-Business-1.0.0)

return {
    LrSdkVersion = 11.0,
    LrSdkMinimumVersion = 6.0,

    LrToolkitIdentifier = 'com.carddrop.lightroom.ingest',
    LrPluginName = 'CardDrop Auto-Ingest',
    LrPluginInfoUrl = 'https://polyformproject.org/licenses/small-business/1.0.0',

    LrForceInitPlugin = true,
    LrInitPlugin = 'Init.lua',
    LrShutdownPlugin = 'Shutdown.lua',

    LrLibraryMenuItems = {
        {
            title = 'CardDrop: Run Pending Ingest Now',
            file = 'RunNow.lua',
        },
        {
            title = 'CardDrop: Export Available Develop Presets',
            file = 'ListPresets.lua',
        },
    },

    VERSION = { major = 1, minor = 0, revision = 0, build = 1 },
}
