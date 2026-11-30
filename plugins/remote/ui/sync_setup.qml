import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Window
import Mtee

// The sync setup (plan 141): three steps in the PluginDialog of the core, 640 px wide, so the
// content is 600 px. Folders, Direction, Compare. The folder rows scroll inside the window, so the
// title and the buttons always stay in view. The core sets backend, ref and dialog after loading:
// the backend is read again at each opening, so ``load`` runs when the backend arrives.
Column {
    id: setup

    property var workspace
    property var backend
    property var ref
    property var dialog

    readonly property int step: setup.backend ? setup.backend.step : 1
    readonly property var folders: setup.backend ? setup.backend.folders : []
    readonly property var serverRoots: setup.backend ? setup.backend.serverRoots : []
    readonly property bool loading: setup.backend ? setup.backend.loading : true

    // The popup holds its content inside the window less 72 px (see first_match.qml). The folder
    // rows get what the other parts leave.
    readonly property real windowHeight: setup.Window.window ? setup.Window.window.height : 800
    readonly property real otherHeight: titleText.height + stepText.height + errorText.height
        + buttonRow.height + 4 * setup.spacing
    readonly property real bodyAvailable: Math.max(160, setup.windowHeight - 72 - setup.otherHeight)

    objectName: "syncSetupDialog"
    width: 600
    spacing: 14

    onBackendChanged: if (setup.backend) setup.backend.load()

    Text {
        id: titleText
        width: parent.width
        text: "Set up sync"
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeTitle
        font.weight: Font.DemiBold
    }

    Text {
        id: stepText
        objectName: "syncSetupStep"
        width: parent.width
        text: setup.backend ? setup.backend.stepText : "Step 1 of 3 · Folders"
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    // Step 1: the folders. One block per watched folder: the switch, the server folder it pairs
    // with, and the optional subfolder to start from.
    Flickable {
        id: folderScroll
        objectName: "syncSetupFolders"
        visible: setup.step === 1
        width: parent.width
        height: Math.min(folderList.implicitHeight, setup.bodyAvailable)
        contentWidth: width
        contentHeight: folderList.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        WheelScrollHandler { flickable: folderScroll }
        ScrollBar.vertical: ThinScrollBar {}

        Column {
            id: folderList
            width: folderScroll.width - 12
            spacing: 18

            Text {
                objectName: "syncSetupLoading"
                visible: setup.loading
                width: parent.width
                text: "Reading your folders…"
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeBody
            }

            Text {
                objectName: "syncSetupNoFolder"
                visible: !setup.loading && setup.folders.length === 0
                width: parent.width
                wrapMode: Text.WordWrap
                text: "This computer has no watched folder yet. Add one to the library, then set up sync."
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeSmall
            }

            Repeater {
                model: setup.folders

                delegate: Column {
                    id: folder
                    required property var modelData
                    required property int index

                    objectName: "syncSetupFolder"
                    width: folderList.width
                    spacing: 8

                    ToggleRow {
                        objectName: "syncSetupOn"
                        width: folder.width
                        label: "Sync this folder"
                        description: folder.modelData.path
                        checked: folder.modelData.on
                        onToggled: (value) => setup.backend.setFolderOn(folder.index, value)
                    }

                    Column {
                        visible: folder.modelData.on === true
                        width: folder.width
                        leftPadding: 26
                        spacing: 8

                        Text {
                            objectName: "syncSetupSuggested"
                            visible: text !== ""
                            width: parent.width - parent.leftPadding
                            wrapMode: Text.WordWrap
                            text: folder.modelData.suggested
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSmall
                        }

                        Text {
                            width: parent.width - parent.leftPadding
                            text: "Server folder"
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSmall
                        }

                        Flow {
                            width: parent.width - parent.leftPadding
                            spacing: 6

                            Repeater {
                                model: setup.serverRoots

                                delegate: FilterChip {
                                    required property var modelData
                                    objectName: "syncSetupRoot"
                                    text: modelData.name
                                    checked: folder.modelData.rootId === modelData.rootId
                                    onToggled: setup.backend.chooseRoot(folder.index, modelData.rootId)
                                }
                            }
                        }

                        Flow {
                            visible: folder.modelData.rootId !== ""
                            width: parent.width - parent.leftPadding
                            spacing: 6

                            FilterChip {
                                objectName: "syncSetupServerWhole"
                                text: "Whole folder"
                                checked: folder.modelData.serverSubpath === ""
                                onToggled: setup.backend.chooseServerFolder(folder.index, "")
                            }

                            Repeater {
                                model: folder.modelData.serverFolders

                                delegate: FilterChip {
                                    required property var modelData
                                    objectName: "syncSetupServerFolder"
                                    text: modelData
                                    checked: folder.modelData.serverSubpath === modelData
                                    onToggled: setup.backend.chooseServerFolder(folder.index, modelData)
                                }
                            }
                        }

                        Text {
                            objectName: "syncSetupPair"
                            visible: folder.modelData.rootId !== ""
                            width: parent.width - parent.leftPadding
                            wrapMode: Text.WordWrap
                            text: "Syncs with " + folder.modelData.serverText
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSmall
                        }

                        Text {
                            visible: folder.modelData.subfolders.length > 0
                            width: parent.width - parent.leftPadding
                            wrapMode: Text.WordWrap
                            text: "Start with one subfolder (optional)"
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSmall
                        }

                        Flow {
                            visible: folder.modelData.subfolders.length > 0
                            width: parent.width - parent.leftPadding
                            spacing: 6

                            FilterChip {
                                objectName: "syncSetupSubWhole"
                                text: "Whole folder"
                                checked: folder.modelData.localSubpath === ""
                                onToggled: setup.backend.chooseSubfolder(folder.index, "")
                            }

                            Repeater {
                                model: folder.modelData.subfolders

                                delegate: FilterChip {
                                    required property var modelData
                                    objectName: "syncSetupSub"
                                    text: modelData
                                    checked: folder.modelData.localSubpath === modelData
                                    onToggled: setup.backend.chooseSubfolder(folder.index, modelData)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // Step 2: the direction. Both are rows with one button each; the chosen one is marked.
    Column {
        objectName: "syncSetupDirection"
        visible: setup.step === 2
        width: parent.width
        spacing: 12

        ActionRow {
            objectName: "syncSetupBoth"
            width: parent.width
            label: "Both ways"
            description: "This computer's new files and changes go to the server, and the server's come here."
            actionText: setup.backend && setup.backend.direction === "both" ? "Chosen" : "Choose"
            actionKind: setup.backend && setup.backend.direction === "both" ? "primary" : "ghost"
            enabledAction: setup.backend ? setup.backend.direction !== "both" : false
            onAction: setup.backend.setDirection("both")
        }

        ActionRow {
            objectName: "syncSetupDownloadOnly"
            width: parent.width
            label: "Server → this computer only"
            description: "Nothing is sent from this computer. You can turn sending on later in the Sync tab."
            actionText: setup.backend && setup.backend.direction === "download_only" ? "Chosen" : "Choose"
            actionKind: setup.backend && setup.backend.direction === "download_only" ? "primary" : "ghost"
            enabledAction: setup.backend ? setup.backend.direction !== "download_only" : false
            onAction: setup.backend.setDirection("download_only")
        }
    }

    // Step 3: the recap. Compare saves the choices and runs the match; the summary follows.
    Column {
        objectName: "syncSetupCompareStep"
        visible: setup.step === 3
        width: parent.width
        spacing: 8

        Text {
            objectName: "syncSetupRecap"
            width: parent.width
            wrapMode: Text.WordWrap
            text: setup.backend ? setup.backend.recap : ""
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeBody
        }

        Text {
            width: parent.width
            wrapMode: Text.WordWrap
            text: "Compare matches this computer's tracks with the server by their audio. Nothing is sent or downloaded until you press Start sync in the summary."
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeSmall
        }
    }

    Text {
        id: errorText
        objectName: "syncSetupError"
        visible: text !== ""
        width: parent.width
        wrapMode: Text.WordWrap
        text: setup.backend ? setup.backend.error : ""
        color: Theme.warning
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    // Right to left: the first child is the rightmost button, the primary one.
    Row {
        id: buttonRow
        width: parent.width
        layoutDirection: Qt.RightToLeft
        spacing: 12

        TextButton {
            objectName: "syncSetupNext"
            visible: setup.step < 3
            text: "Next"
            kind: "primary"
            enabledAction: setup.backend ? setup.backend.canNext : false
            onClicked: setup.backend.next()
        }

        TextButton {
            objectName: "syncSetupCompare"
            visible: setup.step === 3
            text: "Compare"
            kind: "primary"
            enabledAction: !setup.loading
            onClicked: {
                if (setup.backend.compare())
                    setup.dialog.close()
            }
        }

        TextButton {
            objectName: "syncSetupBack"
            visible: setup.step > 1
            text: "Back"
            kind: "ghost"
            onClicked: setup.backend.back()
        }

        TextButton {
            objectName: "syncSetupCancel"
            visible: setup.step === 1
            text: "Cancel"
            kind: "ghost"
            onClicked: setup.dialog.close()
        }
    }
}
