import QtQuick
import QtQuick.Controls.Basic
import Mtee

// The Sync page of MTEE Remote (plans 143 and 145): one tab of the centre windows, opened by the
// Sync button of the Remote window (which does not sync). A centred column, 720 px at most. Title
// and Sync now on one row, the time of the last sync under them; then the backed up folders (a box
// each), the songs being sent, the songs only the server has (foldable by collection, with
// Download), the playlists and likes (foldable), and the conflicts. The core sets workspace, tab,
// groupId, groupIndex, bottomInset and backend after loading.
Rectangle {
    id: page

    property var workspace
    property var tab
    property string groupId: ""
    property int groupIndex: 0
    property int bottomInset: 0
    property var backend

    // The lists are replaced only when their content changed: the backend tells about every step
    // of a send, and a list drawn again each time would lose its folds and flicker.
    property var folders: []
    property var sending: []
    property var collections: []
    property var playlists: []
    property var changes: []
    property var conflicts: []
    property var open: ({})
    readonly property bool canSync: backend ? backend.canSync : false
    readonly property bool showApply: backend ? backend.showApply : false
    readonly property bool canRetry: backend ? backend.canRetry : false

    objectName: "remoteSyncPage"
    color: Theme.editor

    function same(current, fresh) {
        const text = JSON.stringify(fresh)
        return JSON.stringify(current) === text ? current : JSON.parse(text)
    }

    function readRows() {
        if (!page.backend)
            return
        page.folders = page.same(page.folders, page.backend.folderRows)
        page.sending = page.same(page.sending, page.backend.sendingRows)
        page.collections = page.same(page.collections, page.backend.backup.remoteOnly)
        page.playlists = page.same(page.playlists, page.backend.playlistRows)
        page.changes = page.same(page.changes,
            page.backend.changeRows.filter(row => row.tone === "warning"))
        page.conflicts = page.same(page.conflicts, page.backend.conflictRows)
    }

    function isOpen(key, byDefault) {
        return page.open[key] === undefined ? byDefault : page.open[key]
    }

    function toggle(key, byDefault) {
        const next = Object.assign({}, page.open)
        next[key] = !page.isOpen(key, byDefault)
        page.open = next
    }

    // A new folder is not new any more once the page was seen (and left).
    function seen() {
        if (page.backend)
            page.backend.markFoldersSeen()
    }

    onBackendChanged: readRows()
    onVisibleChanged: if (!page.visible) page.seen()
    Component.onDestruction: page.seen()

    Connections {
        target: page.backend ? page.backend : null
        ignoreUnknownSignals: true
        function onChanged() { page.readRows() }
    }

    Flickable {
        id: scroller
        anchors.fill: parent
        anchors.bottomMargin: page.bottomInset
        contentHeight: column.implicitHeight + 70
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        WheelScrollHandler { flickable: scroller }
        ScrollBar.vertical: ThinScrollBar {}

        Column {
            id: column
            objectName: "remoteSyncColumn"
            // Centred, 24 px from the edges at least, 720 px wide at most.
            width: Math.min(720, scroller.width - 48)
            x: Math.max(24, (scroller.width - width) / 2)
            y: 30
            spacing: 14

            // The title and Sync now share a row; the last sync is grey under them.
            Column {
                width: parent.width
                spacing: 2

                SectionLabel { text: "Remote" }

                Item {
                    objectName: "remoteSyncTitleRow"
                    width: parent.width
                    height: Math.max(titleText.implicitHeight, syncNow.implicitHeight)

                    Text {
                        id: titleText
                        anchors.left: parent.left
                        anchors.right: syncNow.left
                        anchors.rightMargin: 12
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        text: "Sync"
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeHeading
                        font.weight: Font.Bold
                    }

                    TextButton {
                        id: syncNow
                        objectName: "remoteSyncNow"
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Sync now"
                        kind: "primary"
                        enabledAction: page.canSync
                        onClicked: page.backend.syncNow()
                    }
                }

                Text {
                    objectName: "remoteSyncStatus"
                    width: parent.width
                    elide: Text.ElideRight
                    text: page.backend ? page.backend.lastSyncText : ""
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSecondary
                }
            }

            // The library folders: a box each. Unticking only stops sending.
            SyncSection {
                objectName: "remoteSyncFolders"
                title: "Backed up folders"

                Repeater {
                    model: page.folders

                    delegate: Item {
                        id: folderEntry
                        required property var modelData

                        objectName: "remoteSyncFolder"
                        width: column.width
                        height: Math.max(56, folderText.implicitHeight + 16)

                        CheckLine {
                            id: folderBox
                            objectName: "remoteSyncFolderBox"
                            x: 0
                            anchors.verticalCenter: parent.verticalCenter
                            width: 16
                            height: 20
                            checked: folderEntry.modelData.ticked
                            onToggled: (value) => page.backend.backup.setTicked(
                                folderEntry.modelData.path, value)
                        }

                        Column {
                            id: folderText
                            anchors.left: parent.left
                            anchors.leftMargin: 28
                            anchors.right: folderStatus.left
                            anchors.rightMargin: 16
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2

                            Row {
                                spacing: 8
                                width: parent.width

                                Text {
                                    width: Math.min(implicitWidth, parent.width
                                        - (newChip.visible ? newChip.width + 8 : 0))
                                    elide: Text.ElideRight
                                    text: folderEntry.modelData.name
                                    color: Theme.textPrimary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontSizeBody
                                }

                                TagChip {
                                    id: newChip
                                    objectName: "remoteSyncNew"
                                    visible: folderEntry.modelData.isNew
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: "New"
                                    tone: "primary"
                                }
                            }

                            Text {
                                width: parent.width
                                elide: Text.ElideMiddle
                                text: folderEntry.modelData.localText + " → "
                                    + folderEntry.modelData.serverText
                                color: Theme.textSecondary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }
                        }

                        Text {
                            id: folderStatus
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            text: folderEntry.modelData.status
                            color: folderEntry.modelData.sending ? Theme.textSecondary : Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSmall
                        }
                    }
                }

                Text {
                    objectName: "remoteSyncNoFolders"
                    visible: page.folders.length === 0
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: "No library folder yet. Add one in the Explorer."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }

                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: "Folders come from your library. Tick one to back it up to "
                        + "music/<folder name> on your server. A new library folder appears here unticked."
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                    lineHeight: 1.15
                }
            }

            // The songs on their way, the one being sent first with its progress.
            SyncSection {
                objectName: "remoteSyncSending"
                title: "Sending"
                count: page.backend ? page.backend.sendingText : ""

                Repeater {
                    model: page.sending

                    delegate: Item {
                        id: sendEntry
                        required property var modelData

                        objectName: "remoteSyncSend"
                        width: column.width
                        height: sendEntry.modelData.state === "sending" ? 46 : 34

                        Text {
                            id: sendName
                            anchors.left: parent.left
                            anchors.right: sendDetail.left
                            anchors.rightMargin: 10
                            y: sendEntry.modelData.state === "sending" ? 6 : 8
                            elide: Text.ElideRight
                            text: sendEntry.modelData.name
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSecondary
                        }

                        Text {
                            id: sendDetail
                            anchors.right: parent.right
                            anchors.baseline: sendName.baseline
                            text: sendEntry.modelData.detail
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeSmall
                        }

                        ProgressLine {
                            objectName: "remoteSyncProgress"
                            visible: sendEntry.modelData.state === "sending"
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: sendName.bottom
                            anchors.topMargin: 6
                            progress: sendEntry.modelData.progress
                        }
                    }
                }

                Repeater {
                    model: page.changes

                    delegate: Text {
                        required property var modelData

                        objectName: "remoteSyncChange"
                        width: column.width
                        elide: Text.ElideRight
                        text: modelData.name + (modelData.count ? " · " + modelData.count : "")
                        color: Theme.warning
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeSmall
                    }
                }

                Text {
                    objectName: "remoteSyncNothing"
                    visible: page.sending.length === 0 && page.changes.length === 0
                    width: parent.width
                    text: "Nothing waiting."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }

                Row {
                    spacing: 8
                    visible: page.showApply || page.canRetry

                    TextButton {
                        objectName: "remoteSyncApply"
                        visible: page.showApply
                        text: "Apply changes (" + (page.backend ? page.backend.pendingCount : 0) + ")"
                        kind: "ghost"
                        enabledAction: page.backend ? !page.backend.busy : false
                        onClicked: page.backend.applyPending()
                    }

                    TextButton {
                        objectName: "remoteSyncRetry"
                        visible: page.canRetry
                        text: "Retry failed"
                        kind: "ghost"
                        enabledAction: page.backend ? !page.backend.busy : false
                        onClicked: page.backend.retryFailed()
                    }
                }
            }

            // The songs only the server has: one fold per collection, songs read when it opens.
            SyncSection {
                objectName: "remoteSyncServerOnly"
                title: "Only on the server"
                count: page.backend && page.backend.backup.remoteOnlyCount > 0
                    ? page.backend.backup.remoteOnlyText : ""

                Repeater {
                    model: page.collections

                    delegate: Column {
                        id: collection
                        required property var modelData

                        readonly property string key: "server:" + collection.modelData.name
                        readonly property bool opened: page.isOpen(collection.key, true)
                        property var songs: []
                        property bool more: false

                        objectName: "remoteSyncCollection"
                        width: column.width

                        function load(offset) {
                            const rows = page.backend.backup.remoteOnlySongs(
                                collection.modelData.name, offset === 0 ? 10 : 50, offset)
                            collection.songs = offset === 0 ? rows : collection.songs.concat(rows)
                            collection.more = collection.songs.length < collection.modelData.songs
                        }

                        onOpenedChanged: if (collection.opened && collection.songs.length === 0)
                            collection.load(0)
                        Component.onCompleted: if (collection.opened) collection.load(0)

                        FoldHeader {
                            objectName: "remoteSyncCollectionHeader"
                            width: parent.width
                            opened: collection.opened
                            title: collection.modelData.label
                            count: collection.modelData.songsText
                            onClicked: page.toggle(collection.key, true)
                        }

                        Column {
                            visible: collection.opened
                            x: 22
                            width: parent.width - 22

                            Item {
                                width: parent.width
                                height: Math.max(collectionNote.implicitHeight, 32) + 8

                                Text {
                                    id: collectionNote
                                    anchors.left: parent.left
                                    anchors.right: downloadAll.left
                                    anchors.rightMargin: 12
                                    anchors.verticalCenter: parent.verticalCenter
                                    wrapMode: Text.WordWrap
                                    text: collection.modelData.note
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontSizeSmall
                                    lineHeight: 1.15
                                }

                                TextButton {
                                    id: downloadAll
                                    objectName: "remoteSyncDownloadAll"
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    implicitHeight: 28
                                    text: "Download all"
                                    kind: "ghost"
                                    onClicked: page.backend.backup.downloadCollection(
                                        collection.modelData.name)
                                }
                            }

                            Repeater {
                                model: collection.songs

                                delegate: Item {
                                    id: songEntry
                                    required property var modelData

                                    objectName: "remoteSyncSong"
                                    width: parent.width
                                    height: 34

                                    Icon {
                                        id: songIcon
                                        anchors.verticalCenter: parent.verticalCenter
                                        name: "cloud"
                                        size: 16
                                        color: Theme.textSecondary
                                    }

                                    Text {
                                        anchors.left: songIcon.right
                                        anchors.leftMargin: 10
                                        anchors.right: songDownload.left
                                        anchors.rightMargin: 10
                                        anchors.verticalCenter: parent.verticalCenter
                                        elide: Text.ElideRight
                                        text: songEntry.modelData.name
                                        color: Theme.textPrimary
                                        font.family: Theme.fontFamily
                                        font.pixelSize: Theme.fontSizeSecondary
                                    }

                                    TextButton {
                                        id: songDownload
                                        objectName: "remoteSyncSongDownload"
                                        anchors.right: parent.right
                                        anchors.verticalCenter: parent.verticalCenter
                                        implicitHeight: 26
                                        text: "Download"
                                        kind: "ghost"
                                        onClicked: page.backend.backup.downloadSong(
                                            songEntry.modelData.trackId)
                                    }
                                }
                            }

                            Item {
                                visible: collection.more
                                width: parent.width
                                height: 34

                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: "Show "
                                        + (collection.modelData.songs - collection.songs.length)
                                        + " more"
                                    color: Theme.textSecondary
                                    font.family: Theme.fontFamily
                                    font.pixelSize: Theme.fontSizeSecondary
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: collection.load(collection.songs.length)
                                }
                            }
                        }
                    }
                }

                Text {
                    objectName: "remoteSyncNoServerOnly"
                    visible: page.collections.length === 0
                    width: parent.width
                    text: "Every song on the server is on this computer."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }

            // What syncs besides the files: the playlists and the likes, in one fold.
            SyncSection {
                objectName: "remoteSyncWhat"
                title: "Playlists and likes"

                FoldHeader {
                    objectName: "remoteSyncPlaylistsHeader"
                    visible: page.playlists.length > 0
                    width: parent.width
                    opened: page.isOpen("playlists", false)
                    title: (page.backend ? page.backend.playlistsText : "").split(" · ")[0]
                    count: (page.backend ? page.backend.playlistsText : "").split(" · ")[1] || ""
                    onClicked: page.toggle("playlists", false)
                }

                Column {
                    visible: page.playlists.length > 0 && page.isOpen("playlists", false)
                    x: 22
                    width: parent.width - 22

                    Repeater {
                        model: page.playlists

                        delegate: Item {
                            id: playlistEntry
                            required property var modelData

                            objectName: "remoteSyncPlaylist"
                            width: parent.width
                            height: 34

                            Icon {
                                id: playlistIcon
                                anchors.verticalCenter: parent.verticalCenter
                                name: playlistEntry.modelData.kind === "likes" ? "heart" : "playlists"
                                size: 16
                                color: Theme.textSecondary
                            }

                            Text {
                                anchors.left: playlistIcon.right
                                anchors.leftMargin: 10
                                anchors.right: playlistSongs.left
                                anchors.rightMargin: 10
                                anchors.verticalCenter: parent.verticalCenter
                                elide: Text.ElideRight
                                text: playlistEntry.modelData.name
                                color: Theme.textPrimary
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSecondary
                            }

                            Text {
                                id: playlistSongs
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                text: playlistEntry.modelData.songsText
                                color: Theme.textMuted
                                font.family: Theme.fontFamily
                                font.pixelSize: Theme.fontSizeSmall
                            }
                        }
                    }
                }

                Text {
                    objectName: "remoteSyncNoPlaylists"
                    visible: page.playlists.length === 0
                    width: parent.width
                    text: "No playlist or like is synced yet."
                    color: Theme.textMuted
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }

            SyncSection {
                objectName: "remoteSyncConflicts"
                title: "Conflicts"

                Repeater {
                    model: page.conflicts

                    delegate: NavItem {
                        required property var modelData

                        objectName: "remoteSyncConflict"
                        width: column.width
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
}
