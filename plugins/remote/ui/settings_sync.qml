import QtQuick
import Mtee

// Plugins > Remote > Sync: the push of this computer (Auto or Manual, plan 126.3), the pull from the
// server (Auto pull, Fetch, plan 126.4), the settings that travel (plan 126.7), the watched folders
// mapped to the server folders (plan 127), and Compare with the server. A note at the top says when
// sync is off, until the first match is done. Built from the rows of Mtee (MTEE 0.3.0): Group,
// ToggleRow, StepperRow, ActionRow, FieldRow, FilterChip, TextButton and the plugin's RemoteChoiceRow.
// ``workspace`` and ``backend`` are set by the core after loading, so every binding reads ``backend``
// with a fallback.
Column {
    id: page

    property var workspace
    property var backend
    readonly property string syncMode: backend ? backend.syncMode : "auto"
    readonly property int idleDelay: backend ? backend.idleDelay : 120
    readonly property int pendingCount: backend ? backend.pendingCount : 0
    readonly property bool autoPull: backend ? backend.autoPull : false
    readonly property bool downloadNew: backend ? backend.downloadNew : false
    readonly property bool connected: backend ? backend.connected : false
    readonly property bool busy: backend ? backend.busy : false
    readonly property bool syncSetUp: backend ? backend.syncSetUp : true
    readonly property string streamLevel: backend ? backend.streamLevel : "original"
    // The folder being linked (its path), and the choice made in its editor.
    property string editingPath: ""
    property string editRootId: ""
    property string editLocalSubpath: ""
    property string editSubpath: ""

    objectName: "remoteSettingsSync"
    spacing: 8

    onConnectedChanged: if (connected) page.backend.loadFolders()
    Component.onCompleted: if (connected) page.backend.loadFolders()

    function openEditor(row) {
        page.editingPath = row.path
        page.editRootId = row.mapped ? row.rootId : ""
        page.editLocalSubpath = row.mapped ? row.localSubpath : ""
        page.editSubpath = row.mapped ? row.subpath : ""
    }

    Text {
        objectName: "remoteSyncOff"
        visible: !page.syncSetUp
        width: page.width
        wrapMode: Text.WordWrap
        text: "Sync is off. Your server's songs are listed and play from the server. To sync this computer's files, link a watched folder to a server folder below, then Compare."
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    // Sync: the push of this computer (plan 126.3). Auto sends on its own once a file has settled;
    // Manual queues the changes until Apply. The fetch from the server is plan 126.4, below.
    Group {
        objectName: "remoteGroupSync"
        title: "Sync"
    }

    RemoteChoiceRow {
        objectName: "remoteSyncMode"
        label: "Sync mode"
        description: "Auto sends new tracks, tag edits, moves and renames on its own. Manual keeps them in a queue until you press Apply."
        options: [{ "key": "auto", "label": "Auto", "name": "remoteSyncAuto" },
                  { "key": "manual", "label": "Manual", "name": "remoteSyncManual" }]
        current: page.syncMode
        onChosen: (key) => page.backend.setSyncMode(key)
    }

    StepperRow {
        objectName: "remoteIdleDelay"
        label: "File idle delay (minutes)"
        description: "Auto mode waits until a file has not changed for this long, so a file still being written is not sent half done."
        value: Math.round(page.idleDelay / 60)
        from: 0
        to: 60
        step: 1
        onChosen: (value) => page.backend.setIdleDelayMinutes(value)
    }

    ActionRow {
        objectName: "remoteApplyPending"
        visible: page.syncMode === "manual"
        label: "Pending changes"
        description: "Changes of this computer that wait for you. Nothing is sent in Manual mode until you press Apply."
        actionText: "Apply pending changes (" + page.pendingCount + ")"
        actionKind: "primary"
        enabledAction: !page.busy && page.pendingCount > 0
        onAction: page.backend.applyPending()
    }

    // Server to computer (plan 126.4): Auto pull follows the server as changes come; otherwise a
    // change of another device reaches this computer on Fetch.
    ToggleRow {
        objectName: "remoteAutoPull"
        label: "Auto pull"
        description: "Bring in the changes of your other devices on their own, as the server reports them. Off: press Fetch."
        checked: page.autoPull
        onToggled: (value) => page.backend.setAutoPull(value)
    }

    ToggleRow {
        objectName: "remoteDownloadNew"
        label: "Download new server tracks"
        description: "A track added on another device is downloaded into its mapped folder. Off: it shows as Server only, and plays after a download."
        checked: page.downloadNew
        onToggled: (value) => page.backend.setDownloadNew(value)
    }

    ActionRow {
        objectName: "remoteFetch"
        visible: page.connected
        label: "Changes from the server"
        description: "Apply what changed on the server since the last fetch: new tracks, tag edits, moves and deletions of your other devices."
        actionText: page.backend && page.backend.fetching ? "Fetching…" : "Fetch"
        actionKind: "ghost"
        enabledAction: !page.busy && !(page.backend && page.backend.fetching)
        onAction: page.backend.fetchNow()
    }

    // Settings that travel (plan 126.7): one switch per synced setting of the core, on by default.
    // What never travels is said under the switches.
    Group {
        objectName: "remoteGroupTravel"
        title: "Settings that travel"

        Repeater {
            model: page.backend ? page.backend.travelRows : []

            delegate: ToggleRow {
                required property var modelData

                objectName: "remoteTravel_" + modelData.key
                label: modelData.label
                description: "Sent to your other devices and to the server. Off: this computer keeps its own value."
                checked: modelData.enabled
                onToggled: (value) => page.backend.setTravel(modelData.key, value)
            }
        }

        Text {
            width: parent.width
            topPadding: 4
            wrapMode: Text.WordWrap
            text: "Never travels: library folders, the audio output device, the window size and position, and the data folders."
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeSmall
        }
    }

    // Folders: one row per watched folder of this computer, with its server folder. Shown only
    // when connected, since the server folders are read from the server.
    Group {
        objectName: "remoteGroupFolders"
        visible: page.connected
        title: "Folders"
    }

    Repeater {
        objectName: "remoteFolders"
        model: page.connected && page.backend ? page.backend.folderRows : []

        delegate: Column {
            id: folderEntry
            required property var modelData

            width: page.width
            spacing: 0

            ActionRow {
                objectName: "remoteFolder"
                width: folderEntry.width
                label: folderEntry.modelData.path
                description: folderEntry.modelData.mapped
                    ? "Synced with this server folder. Tracks are matched by their audio."
                    : "Not synced yet. Link it to a server folder to start the first match."
                detail: folderEntry.modelData.text
                actionText: folderEntry.modelData.mapped ? "Change" : "Link"
                actionKind: "ghost"
                enabledAction: !page.busy
                onAction: page.openEditor(folderEntry.modelData)
            }

            Column {
                id: editor
                visible: page.editingPath === folderEntry.modelData.path
                width: folderEntry.width
                leftPadding: 0
                topPadding: 4
                bottomPadding: 12
                spacing: 8

                Flow {
                    width: parent.width
                    spacing: 6

                    Repeater {
                        model: page.backend ? page.backend.serverRoots : []

                        delegate: FilterChip {
                            id: rootChip
                            required property var modelData
                            objectName: "remoteRootChoice"
                            text: rootChip.modelData.name
                            checked: page.editRootId === rootChip.modelData.rootId
                            onToggled: page.editRootId = rootChip.modelData.rootId
                        }
                    }
                }

                FieldRow {
                    objectName: "remoteLocalSubfolder"
                    label: "Local subfolder"
                    description: "Optional. A folder inside this watched folder, for example baile. Empty syncs the whole folder. It must exist."
                    placeholder: "Whole folder"
                    value: page.editLocalSubpath
                    onEdited: (text) => page.editLocalSubpath = text
                }

                FieldRow {
                    objectName: "remoteSubfolder"
                    label: "Server subfolder"
                    description: "Optional. A folder inside the server folder, for example Incoming. Empty links the whole folder."
                    placeholder: "Whole folder"
                    value: page.editSubpath
                    onEdited: (text) => page.editSubpath = text
                }

                Row {
                    spacing: 12

                    TextButton {
                        objectName: "remoteSaveFolder"
                        text: "Save"
                        kind: "primary"
                        enabledAction: !page.busy && page.editRootId !== ""
                        onClicked: {
                            page.backend.saveFolder(folderEntry.modelData.path, page.editRootId, page.editLocalSubpath, page.editSubpath)
                            page.editingPath = ""
                        }
                    }

                    TextButton {
                        objectName: "remoteRemoveFolder"
                        text: "Remove mapping"
                        kind: "ghost"
                        visible: folderEntry.modelData.mapped
                        enabledAction: !page.busy
                        onClicked: {
                            page.backend.removeFolder(folderEntry.modelData.path)
                            page.editingPath = ""
                        }
                    }

                    TextButton {
                        objectName: "remoteCancelFolder"
                        text: "Cancel"
                        kind: "ghost"
                        onClicked: page.editingPath = ""
                    }
                }
            }
        }
    }

    ActionRow {
        objectName: "remoteCompare"
        visible: page.connected
        label: "Compare with the server"
        description: "Match this computer's tracks with the server again and show the summary. It only adds links; nothing is removed, and nothing is sent before you press Start sync."
        actionText: "Compare"
        enabledAction: !page.busy
        onAction: page.backend.compareNow()
    }
}
