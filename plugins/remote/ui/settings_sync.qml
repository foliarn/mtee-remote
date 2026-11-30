import QtQuick
import Mtee

// Plugins > Remote > Sync: the settings of the push of this computer (Auto or Manual, plan 126.3), the
// pull from the server (Auto pull, plan 126.4), the settings that travel (plan 126.7). A note at the
// top says when sync is off, until the first match is done. The folders, Sync now and the changes
// waiting are on the Sync page (``sync_page.qml``). Built from the rows of Mtee (MTEE 0.3.0): Group,
// ToggleRow, StepperRow and ActionRow, TextButton, and the plugin's RemoteChoiceRow. ``workspace``
// and ``backend`` are set by the core after loading, so every binding reads ``backend`` with a
// fallback.
Column {
    id: page

    property var workspace
    property var backend
    readonly property string syncMode: backend ? backend.syncMode : "auto"
    readonly property int idleDelay: backend ? backend.idleDelay : 120
    readonly property int pendingCount: backend ? backend.pendingCount : 0
    readonly property bool autoPull: backend ? backend.autoPull : false
    readonly property bool downloadNew: backend ? backend.downloadNew : false
    readonly property bool busy: backend ? backend.busy : false
    readonly property bool syncSetUp: backend ? backend.syncSetUp : true
    readonly property bool sendChanges: backend ? backend.sendChanges : false

    objectName: "remoteSettingsSync"
    spacing: 8

    Text {
        objectName: "remoteSyncOff"
        visible: !page.syncSetUp
        width: page.width
        wrapMode: Text.WordWrap
        text: "Sync is off. Your server's songs are listed and play from the server. To sync this computer's files, set up sync on the Sync page."
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    TextButton {
        objectName: "remoteSetupSync"
        visible: !page.syncSetUp
        text: "Set up sync…"
        kind: "primary"
        enabledAction: !page.busy
        onClicked: page.backend.openSetup()
    }

    // Sync: the push of this computer (plan 126.3). Auto sends on its own once a file has settled;
    // Manual queues the changes until Apply (the Sync page has Apply and the changes waiting).
    Group {
        objectName: "remoteGroupSync"
        title: "Sync"
    }

    // Once sync is set up: off keeps this computer's changes on this computer (plan 141).
    ToggleRow {
        objectName: "remoteSendChanges"
        visible: page.syncSetUp
        label: "Send this computer's changes"
        description: "On: new files, tag edits and moves go to the server. Off: only the server's changes come here."
        checked: page.sendChanges
        onToggled: (value) => page.backend.setSendChanges(value)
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

    // Server to computer (plan 126.4): Auto pull follows the server as changes come; otherwise the
    // changes of another device reach this computer on Sync (the Sync page).
    ToggleRow {
        objectName: "remoteAutoPull"
        label: "Auto pull"
        description: "Bring in the changes of your other devices on their own, as the server reports them. Off: press Sync on the Sync page."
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
}
