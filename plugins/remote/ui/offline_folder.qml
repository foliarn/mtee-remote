import QtQuick
import QtQuick.Controls.Basic
import Mtee

// "Make available offline" (plan 141, S3): asks once where the copies of a server folder go. One
// row per watched folder, the first one chosen. Confirm maps the server folder to it and starts the
// download; a refusal stays in the dialog. The core sets backend, ref and dialog after loading.
Column {
    id: offline

    property var workspace
    property var backend
    property var ref
    property var dialog

    readonly property var folders: offline.backend ? offline.backend.folders : []
    readonly property int selected: offline.backend ? offline.backend.selected : 0

    objectName: "offlineFolderDialog"
    width: 440
    spacing: 14

    Text {
        id: titleText
        width: parent.width
        text: "Where should offline copies go?"
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeTitle
        font.weight: Font.DemiBold
    }

    Text {
        width: parent.width
        wrapMode: Text.WordWrap
        text: "Copies of the server's songs are kept in a folder of your library, in the server's folders. Sync stays off."
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    Column {
        id: folderList
        objectName: "offlineFolders"
        width: parent.width
        spacing: 10

        Repeater {
            model: offline.folders

            delegate: ActionRow {
                required property var modelData
                required property int index

                objectName: "offlineFolder"
                width: folderList.width
                label: modelData.name
                description: modelData.path
                actionText: offline.selected === index ? "Chosen" : "Choose"
                actionKind: offline.selected === index ? "primary" : "ghost"
                enabledAction: offline.selected !== index
                onAction: offline.backend.choose(index)
            }
        }

        Text {
            objectName: "offlineNoFolder"
            visible: offline.folders.length === 0
            width: parent.width
            wrapMode: Text.WordWrap
            text: offline.backend ? offline.backend.noFolderText : ""
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeSmall
        }
    }

    Text {
        id: errorText
        objectName: "offlineError"
        visible: text !== ""
        width: parent.width
        wrapMode: Text.WordWrap
        text: offline.backend ? offline.backend.error : ""
        color: Theme.warning
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    // Right to left: the first child is the rightmost button, the primary one.
    Row {
        width: parent.width
        layoutDirection: Qt.RightToLeft
        spacing: 12

        TextButton {
            objectName: "offlineConfirm"
            text: "Make available offline"
            kind: "primary"
            enabledAction: offline.backend ? offline.backend.canConfirm : false
            onClicked: {
                if (offline.backend.confirm())
                    offline.dialog.close()
            }
        }

        TextButton {
            objectName: "offlineCancel"
            text: "Cancel"
            kind: "ghost"
            onClicked: offline.dialog.close()
        }
    }
}
