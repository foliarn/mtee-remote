import QtQuick
import Mtee

// Plugins > Remote > Backups: a copy of the database sent to the server, on a schedule or now, with
// the retention of the copies and the list of the backups on the server. Restore asks the person to
// confirm in MTEE; Delete asks first in one ConfirmDialog (plan 126.8). Built from the rows of Mtee
// (MTEE 0.3.0): Group, StepperRow, ActionRow, TextButton, and the plugin's RemoteChoiceRow. ``workspace``
// and ``backend`` are set by the core after loading, so every binding reads ``backend`` with a
// fallback.
Column {
    id: page

    property var workspace
    property var backend
    readonly property bool busy: backend ? backend.busy : false
    readonly property bool connected: backend ? backend.connected : false

    objectName: "remoteSettingsBackups"
    spacing: 8

    // The one question of this tab: delete a backup. ``pending`` names it.
    function ask(id, name) {
        confirm.pending = { "kind": "delete", "id": id }
        confirm.title = "Delete this backup?"
        confirm.text = name + ". It moves to the server's trash and leaves this list."
        confirm.buttons = [{ "key": "cancel", "label": "Cancel", "kind": "ghost" },
                           { "key": "confirm", "label": "Delete backup", "kind": "danger" }]
        confirm.open()
    }

    Group {
        objectName: "remoteGroupBackups"
        visible: page.connected
        title: "Backups"
    }

    RemoteChoiceRow {
        objectName: "remoteBackupSchedule"
        visible: page.connected
        label: "Automatic backup"
        description: "A copy of the MTEE database is sent to the server. Music files are not part of it."
        options: [{ "key": "daily", "label": "Daily", "name": "remoteBackupDaily" },
                  { "key": "weekly", "label": "Weekly", "name": "remoteBackupWeekly" },
                  { "key": "off", "label": "Off", "name": "remoteBackupOff" }]
        current: page.backend ? page.backend.backupSchedule : "off"
        onChosen: (key) => page.backend.setBackupSchedule(key)
    }

    StepperRow {
        objectName: "remoteKeepDaily"
        visible: page.connected
        label: "Daily backups kept"
        description: "Older daily backups are deleted from the server."
        value: page.backend ? page.backend.backupKeepDaily : 30
        from: 0
        to: 365
        step: 1
        onChosen: (value) => page.backend.setKeepDaily(value)
    }

    StepperRow {
        objectName: "remoteKeepWeekly"
        visible: page.connected
        label: "Weekly backups kept"
        description: "The oldest backup of each week is kept longer."
        value: page.backend ? page.backend.backupKeepWeekly : 12
        from: 0
        to: 104
        step: 1
        onChosen: (value) => page.backend.setKeepWeekly(value)
    }

    ActionRow {
        objectName: "remoteBackupNow"
        visible: page.connected
        label: "Back up now"
        description: "Send a copy of the database to the server at once."
        detail: page.backend ? page.backend.lastBackupText : ""
        actionText: page.backend && page.backend.backingUp ? "Backing up…" : "Back up now"
        actionKind: "ghost"
        enabledAction: !page.busy && !(page.backend && page.backend.backingUp)
        onAction: page.backend.backUpNow()
    }

    Item {
        // Reads the list when the tab is opened while connected; a connection reads it on its own.
        objectName: "remoteBackupsLoader"
        visible: false
        Component.onCompleted: if (page.connected && page.backend) page.backend.refreshBackups()
    }

    Text {
        objectName: "remoteBackupsHeading"
        visible: backupList.count > 0
        text: "Backups on the server"
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    Repeater {
        id: backupList
        model: page.backend ? page.backend.backups : []

        delegate: Item {
            id: backupEntry
            required property var modelData

            objectName: "remoteBackup"
            width: page.width
            height: 56

            Column {
                anchors.left: parent.left
                anchors.right: backupButtons.left
                anchors.rightMargin: 24
                anchors.verticalCenter: parent.verticalCenter
                spacing: 2

                Text {
                    width: parent.width
                    elide: Text.ElideRight
                    text: backupEntry.modelData.when + " · " + backupEntry.modelData.kind
                    color: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeBody
                }

                Text {
                    width: parent.width
                    elide: Text.ElideRight
                    text: backupEntry.modelData.device + " · " + backupEntry.modelData.size
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }

            Row {
                id: backupButtons
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: 6

                TextButton {
                    objectName: "remoteRestoreBackup"
                    text: "Restore…"
                    kind: "ghost"
                    enabledAction: !page.busy
                    onClicked: page.backend.restoreBackup(backupEntry.modelData.backupId)
                }

                TextButton {
                    objectName: "remoteDeleteBackup"
                    text: "Delete…"
                    kind: "ghost"
                    enabledAction: !page.busy
                    onClicked: page.ask(backupEntry.modelData.backupId,
                        backupEntry.modelData.when + " · " + backupEntry.modelData.kind)
                }
            }
        }
    }

    // The question of ``ask``: nothing is deleted before the danger button is pressed.
    ConfirmDialog {
        id: confirm
        objectName: "remoteConfirm"
        property var pending: ({})
        onAnswered: (key) => {
            const asked = confirm.pending
            confirm.pending = ({})
            if (key !== "confirm" || !page.backend)
                return
            if (asked.kind === "delete")
                page.backend.deleteBackup(asked.id)
        }
    }
}
