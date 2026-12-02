import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Window
import Mtee

// "Back up this computer's music?" (plan 145), in the PluginDialog of the core: 540 px wide, so the
// content is 500 px. The library folders that are not backed up yet, each with a box (all unticked),
// its path and collection, and what the comparison with the server found. The one-time tidy of a
// server that holds loose songs is a notice above the list. Nothing is sent before the primary
// button; Later only closes (the backend remembers that the offer was made). The core sets
// workspace, backend, ref and dialog after loading, so every binding reads them with a fallback.
Column {
    id: offer

    property var workspace
    property var backend
    property var ref
    property var dialog

    // The rows are replaced only when their content changed: the comparison reports its progress
    // many times a second, and the list must not be drawn again each time.
    property var folders: []
    readonly property var tidy: offer.backend ? offer.backend.tidyOffer : ({})
    readonly property bool tidyShown: offer.tidy && offer.tidy.available === true
    readonly property bool analysing: offer.backend ? offer.backend.analysing : false
    readonly property real windowHeight: offer.Window.window ? offer.Window.window.height : 800
    // The popup holds its content inside the window less 72 px; the list gets what the rest leaves.
    readonly property real otherHeight: titleText.height + introText.height + noteText.height
        + buttonRow.height + (notice.visible ? notice.height : 0) + 5 * offer.spacing
    readonly property real listAvailable: Math.max(120, offer.windowHeight - 72 - offer.otherHeight)

    objectName: "backupDialog"
    width: 500
    spacing: 12

    function readFolders() {
        const rows = offer.backend
            ? offer.backend.folders.filter(row => !row.ticked || row.legacy) : []
        const fresh = JSON.stringify(rows)
        if (fresh !== JSON.stringify(offer.folders))
            offer.folders = JSON.parse(fresh)
    }

    onBackendChanged: {
        offer.readFolders()
        if (offer.backend) offer.backend.refresh()
    }
    onRefChanged: if (offer.backend) offer.backend.refresh()

    Connections {
        target: offer.backend ? offer.backend : null
        ignoreUnknownSignals: true
        function onChanged() { offer.readFolders() }
    }

    function percent() {
        return Math.round((offer.backend ? offer.backend.analysisProgress : 0) * 100)
    }

    Text {
        id: titleText
        width: parent.width
        text: "Back up this computer's music?"
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeTitle
        font.weight: Font.DemiBold
    }

    Text {
        id: introText
        width: parent.width
        wrapMode: Text.WordWrap
        text: "Each library folder you tick is copied to its own collection on your server, under "
            + "music. You can change this later in Sync."
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSecondary
    }

    // The server holds songs that match a library folder: they are moved, not uploaded again.
    Rectangle {
        id: notice
        objectName: "backupTidyNotice"
        visible: offer.tidyShown
        width: parent.width
        height: noticeBody.implicitHeight + 20
        color: Theme.editor
        radius: Theme.radius

        Rectangle {
            width: 3
            height: parent.height
            radius: 2
            color: Theme.primary
        }

        Column {
            id: noticeBody
            x: 14
            y: 10
            width: parent.width - 28
            spacing: 3

            Text {
                width: parent.width
                text: offer.tidyShown ? offer.tidy.title : ""
                wrapMode: Text.WordWrap
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeSecondary
            }

            Text {
                width: parent.width
                text: offer.tidyShown ? offer.tidy.text : ""
                wrapMode: Text.WordWrap
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeSmall
            }
        }
    }

    Rectangle {
        id: listBox
        width: parent.width
        height: Math.min(rows.implicitHeight + 4, offer.listAvailable)
        color: Theme.editor
        radius: Theme.radius

        Flickable {
            id: scroll
            objectName: "backupScroll"
            anchors.fill: parent
            anchors.topMargin: 2
            anchors.bottomMargin: 2
            contentWidth: width
            contentHeight: rows.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            WheelScrollHandler { flickable: scroll }
            ScrollBar.vertical: ThinScrollBar {}

            Column {
                id: rows
                x: 12
                width: scroll.width - 24

                Repeater {
                    model: offer.folders

                    delegate: Item {
                        id: row
                        required property var modelData
                        required property int index

                        objectName: "backupFolder"
                        width: rows.width
                        height: lines.implicitHeight + 20

                        Rectangle {
                            visible: row.index > 0
                            width: parent.width
                            height: 1
                            color: Theme.separator
                        }

                        CheckLine {
                            id: box
                            objectName: "backupFolderBox"
                            x: 0
                            y: 12
                            width: 16
                            height: 20
                            checked: row.modelData.selected
                            onToggled: (value) => offer.backend.setSelected(row.modelData.path, value)
                        }

                        Column {
                            id: lines
                            anchors.left: parent.left
                            anchors.leftMargin: 28
                            anchors.right: parent.right
                            y: 10
                            spacing: 2

                            Item {
                                width: parent.width
                                height: nameText.implicitHeight

                                Text {
                                    id: nameText
                                    anchors.left: parent.left
                                    anchors.right: songsText.left
                                    anchors.rightMargin: 10
                                    elide: Text.ElideRight
                                    text: row.modelData.name
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontSizeSecondary
                                }

                                Text {
                                    id: songsText
                                    anchors.right: parent.right
                                    anchors.baseline: nameText.baseline
                                    text: row.modelData.previewReady
                                        ? row.modelData.songs.toLocaleString(Qt.locale("en_US"), "f", 0)
                                            + (row.modelData.songs === 1 ? " song" : " songs")
                                        : ""
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontSizeSmall
                                }
                            }

                            Text {
                                width: parent.width
                                elide: Text.ElideMiddle
                                text: row.modelData.localText
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }

                            Text {
                                width: parent.width
                                elide: Text.ElideRight
                                text: "→ " + row.modelData.serverText
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }

                            Text {
                                objectName: "backupFolderSummary"
                                topPadding: 2
                                width: parent.width
                                elide: Text.ElideRight
                                text: row.modelData.previewReady ? row.modelData.summary
                                    : offer.analysing ? "Comparing with the server… " + offer.percent() + " %"
                                    : ""
                                visible: text.length > 0
                                color: row.modelData.previewReady ? Theme.textPrimary : Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }

                            Text {
                                topPadding: 2
                                width: parent.width
                                wrapMode: Text.WordWrap
                                visible: row.modelData.movesText.length > 0
                                text: row.modelData.movesText
                                color: Theme.primary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }
                        }
                    }
                }

                Text {
                    objectName: "backupNoFolders"
                    visible: offer.folders.length === 0
                    width: parent.width
                    topPadding: 12
                    bottomPadding: 12
                    wrapMode: Text.WordWrap
                    text: "Every library folder is already backed up."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }
        }
    }

    Text {
        id: noteText
        width: parent.width
        wrapMode: Text.WordWrap
        text: "Nothing is sent until you press Back up. Streaming already works without it."
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    Row {
        id: buttonRow
        anchors.right: parent.right
        spacing: 8

        TextButton {
            objectName: "backupLater"
            text: "Later"
            kind: "ghost"
            onClicked: {
                if (offer.backend) offer.backend.later()
                if (offer.dialog) offer.dialog.close()
            }
        }

        TextButton {
            objectName: "backupStart"
            text: offer.backend ? offer.backend.startLabel : "Back up"
            kind: "primary"
            enabledAction: offer.backend ? offer.backend.canStart : false
            onClicked: {
                offer.backend.start()
                if (offer.dialog) offer.dialog.close()
            }
        }
    }
}
