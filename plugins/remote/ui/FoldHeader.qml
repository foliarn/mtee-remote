import QtQuick
import Mtee

// The head of a fold on the Sync page: a chevron, the title and a small grey count; a click folds.
Item {
    id: head

    property bool opened: true
    property string title: ""
    property string count: ""
    signal clicked()

    implicitHeight: 28

    Icon {
        id: chevron
        anchors.verticalCenter: parent.verticalCenter
        name: head.opened ? "chevron-down" : "chevron-right"
        size: 14
        color: Theme.textSecondary
    }

    Text {
        id: label
        anchors.left: chevron.right
        anchors.leftMargin: 8
        anchors.verticalCenter: parent.verticalCenter
        width: Math.min(implicitWidth, parent.width - 22 - countText.width - 8)
        elide: Text.ElideRight
        text: head.title
        color: Theme.textPrimary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeBody
    }

    Text {
        id: countText
        anchors.left: label.right
        anchors.leftMargin: 8
        anchors.verticalCenter: parent.verticalCenter
        text: head.count
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: head.clicked()
    }
}
