import QtQuick
import QtQuick.Controls.Basic
import Mtee

// The Sync page of MTEE Remote (plan 143): one tab of the centre windows. Its status line says what
// the sync does (Sync is off, Syncing, Last synced, Offline); then the folders that sync (Edit,
// Stop syncing, Add a folder), what syncs (playlists and likes), the changes waiting (Apply in
// Manual mode, Retry when one failed) and the conflicts (a click opens the conflict). Stop syncing
// asks first in one ConfirmDialog. The core sets workspace, tab, groupId, groupIndex, bottomInset and
// backend after loading.
Rectangle {
    id: page

    property var workspace
    property var tab
    property string groupId: ""
    property int groupIndex: 0
    property int bottomInset: 0
    property var backend
    readonly property bool syncSetUp: backend ? backend.syncSetUp : false
    readonly property bool canSync: backend ? backend.canSync : false
    readonly property bool showApply: backend ? backend.showApply : false
    readonly property bool canRetry: backend ? backend.canRetry : false
    readonly property var folders: backend ? backend.folderRows : []
    readonly property var changes: backend ? backend.changeRows : []
    readonly property var conflicts: backend ? backend.conflictRows : []

    objectName: "remoteSyncPage"
    color: Theme.editor

    // The question of Stop syncing: nothing is unlinked before the danger button is pressed.
    function askStop(path, name) {
        confirm.pending = path
        confirm.title = "Stop syncing " + name + "?"
        confirm.text = "Its files stay on this computer and on the server."
        confirm.buttons = [{ "key": "cancel", "label": "Cancel", "kind": "ghost" },
                           { "key": "confirm", "label": "Stop syncing", "kind": "danger" }]
        confirm.open()
    }

    Flickable {
        id: scroller
        anchors.fill: parent
        anchors.bottomMargin: page.bottomInset
        contentHeight: column.implicitHeight + 40
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        WheelScrollHandler { flickable: scroller }
        ScrollBar.vertical: ThinScrollBar {}

        Column {
            id: column
            objectName: "remoteSyncColumn"
            // The column of the settings pages: 24 px from the left edge, 720 px wide at most.
            x: 24
            y: 30
            width: Math.min(720, scroller.width - 48)
            spacing: 14

            Column {
                width: parent.width
                spacing: 2

                SectionLabel { text: "Remote" }

                Text {
                    text: "Sync"
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeHeading
                    font.weight: Font.Bold
                }

                Text {
                    objectName: "remoteSyncStatus"
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: page.backend ? page.backend.statusText : ""
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSecondary
                }

                Row {
                    spacing: 12

                    TextButton {
                        objectName: "remoteSyncSetUp"
                        visible: !page.syncSetUp
                        text: "Set up sync…"
                        kind: "primary"
                        onClicked: page.backend.openSetup()
                    }

                    TextButton {
                        objectName: "remoteSyncNow"
                        visible: page.syncSetUp
                        text: "Sync now"
                        kind: "primary"
                        enabledAction: page.canSync
                        onClicked: page.backend.syncNow()
                    }

                    TextButton {
                        objectName: "remoteSyncApply"
                        visible: page.showApply
                        text: "Apply changes (" + (page.backend ? page.backend.pendingCount : 0) + ")"
                        kind: "ghost"
                        enabledAction: page.backend ? !page.backend.busy : false
                        onClicked: page.backend.applyPending()
                    }
                }
            }

            // The folders that sync: this folder, its server folder and the direction.
            Group {
                objectName: "remoteSyncFolders"
                title: "Folders"

                Repeater {
                    model: page.folders

                    delegate: Item {
                        id: folderEntry
                        required property var modelData

                        objectName: "remoteSyncFolder"
                        width: page.width
                        height: 56

                        Column {
                            anchors.left: parent.left
                            anchors.right: folderButtons.left
                            anchors.rightMargin: 24
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2

                            Text {
                                width: parent.width
                                elide: Text.ElideRight
                                text: folderEntry.modelData.localText + " ↔ " + folderEntry.modelData.serverText
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeBody
                            }

                            Text {
                                width: parent.width
                                elide: Text.ElideRight
                                text: folderEntry.modelData.direction
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }
                        }

                        Row {
                            id: folderButtons
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 6

                            TextButton {
                                objectName: "remoteSyncEdit"
                                text: "Edit"
                                kind: "ghost"
                                onClicked: page.backend.openSetup()
                            }

                            TextButton {
                                objectName: "remoteSyncStop"
                                text: "Stop syncing"
                                kind: "ghost"
                                enabledAction: page.backend ? !page.backend.busy : false
                                onClicked: page.askStop(folderEntry.modelData.path, folderEntry.modelData.name)
                            }
                        }
                    }
                }

                Text {
                    objectName: "remoteSyncNoFolders"
                    visible: page.folders.length === 0
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: "No folder syncs yet."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }

                TextButton {
                    objectName: "remoteSyncAddFolder"
                    text: "+ Add a folder"
                    kind: "ghost"
                    onClicked: page.backend.openSetup()
                }
            }

            // What syncs, counted from the plugin's tables (read only).
            Group {
                objectName: "remoteSyncWhat"
                title: "Playlists and likes"

                Text {
                    objectName: "remoteSyncCounts"
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: page.backend ? page.backend.countsText : ""
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeBody
                }
            }

            Group {
                objectName: "remoteSyncChanges"
                title: "Changes waiting"

                TextButton {
                    objectName: "remoteSyncRetry"
                    visible: page.canRetry
                    text: "Retry failed"
                    kind: "ghost"
                    enabledAction: page.backend ? !page.backend.busy : false
                    onClicked: page.backend.retryFailed()
                }

                Repeater {
                    model: page.changes

                    delegate: Text {
                        required property var modelData

                        objectName: "remoteSyncChange"
                        width: page.width
                        elide: Text.ElideRight
                        text: modelData.name + (modelData.count ? " · " + modelData.count : "")
                        color: modelData.tone === "warning" ? Theme.warning : Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeSmall
                    }
                }

                Text {
                    objectName: "remoteSyncNothing"
                    visible: page.changes.length === 0
                    width: parent.width
                    text: "Nothing waiting."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }

            Group {
                objectName: "remoteSyncConflicts"
                title: "Conflicts"

                Repeater {
                    model: page.conflicts

                    delegate: NavItem {
                        required property var modelData

                        objectName: "remoteSyncConflict"
                        width: page.width
                        size: "regular"
                        leading: modelData.icon ? modelData.icon : "alert"
                        title: modelData.name
                        subtitle: modelData.id === "more" ? "Show all" : ""
                        onClicked: page.backend.openConflict(modelData.id)
                    }
                }

                Text {
                    objectName: "remoteSyncNoConflicts"
                    visible: page.conflicts.length === 0
                    width: parent.width
                    text: "No conflicts."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }
        }
    }

    // The question of Stop syncing: its danger button is the only one that acts.
    ConfirmDialog {
        id: confirm
        objectName: "remoteSyncConfirm"
        property string pending: ""
        onAnswered: (key) => {
            const path = confirm.pending
            confirm.pending = ""
            if (key === "confirm" && page.backend)
                page.backend.stopSyncing(path)
        }
    }
}
