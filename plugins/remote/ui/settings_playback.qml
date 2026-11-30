import QtQuick
import Mtee

// Plugins > Remote > Playback: the quality of a server track that is not on this computer, and the
// size of the copies kept here for offline play, with Clear cache (plans 127.5 and 127.6). Shown with
// or without a connection, since the cache is on this computer. Built from the rows of Mtee (MTEE
// 0.3.0): Group, ActionRow, StepperRow, and the plugin's RemoteChoiceRow. ``workspace`` and ``backend`` are
// set by the core after loading, so every binding reads ``backend`` with a fallback.
Column {
    id: page

    property var workspace
    property var backend
    readonly property bool busy: backend ? backend.busy : false
    readonly property string streamLevel: backend ? backend.streamLevel : "original"

    objectName: "remoteSettingsPlayback"
    spacing: 8

    Group {
        objectName: "remoteGroupPlayback"
        title: "Playback"
    }

    RemoteChoiceRow {
        objectName: "remoteStreamLevel"
        label: "Quality on this computer"
        description: "The quality of a track that is not on this computer. Original plays the file as it is and keeps a copy for offline play. The other levels are converted on the server and are not kept here."
        options: [{ "key": "original", "label": "Original", "name": "remoteLevelOriginal" },
                  { "key": "lossless", "label": "Lossless", "name": "remoteLevelLossless" },
                  { "key": "320", "label": "320 kbps", "name": "remoteLevel320" },
                  { "key": "128", "label": "128 kbps", "name": "remoteLevel128" }]
        current: page.streamLevel
        onChosen: (key) => page.backend.setStreamLevel(key)
    }

    StepperRow {
        objectName: "remoteCacheSize"
        label: "Cache size (GB)"
        description: "Copies of server tracks kept on this computer for offline play. The ones played longest ago are removed first."
        value: page.backend ? page.backend.cacheGb : 10
        from: 1
        to: 200
        step: 1
        onChosen: (value) => page.backend.setCacheGb(value)
    }

    ActionRow {
        objectName: "remoteClearCache"
        label: "Stream cache"
        description: "Removes the copies kept for offline play. Your own tracks and the files of the library are not touched."
        detail: page.backend ? page.backend.cacheText : ""
        actionText: "Clear cache"
        actionKind: "ghost"
        enabledAction: !page.busy
        onAction: page.backend.clearCache()
    }

    // The core sets backend after the page is created, so the size is read when it arrives (the
    // creation of the page is too early: the backend is still unset then).
    onBackendChanged: if (page.backend) page.backend.refreshCache()

    // While the tab is open, the size is read again every few seconds: a song that playback keeps
    // in the cache shows at once, and Clear cache answers through the backend's own job.
    Timer {
        objectName: "remoteCacheTimer"
        interval: 5000
        repeat: true
        running: page.visible && !!page.backend
        onTriggered: page.backend.refreshCache()
    }
}
