import QtQuick
import Mtee

// A titled group of the Sync page: the look of the core's Group (18 px title, a rule, 20 px above),
// with a small grey ``count`` next to the title ("3 songs left · 168 MB").
Column {
    id: section

    property string title: ""
    property string count: ""

    width: parent ? parent.width : 0
    topPadding: 20
    bottomPadding: 4
    spacing: 8

    Row {
        spacing: 10

        Text {
            id: titleText
            text: section.title
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeTitle
            font.weight: Font.DemiBold
        }

        Text {
            visible: section.count.length > 0
            anchors.baseline: titleText.baseline
            text: section.count
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeSmall
        }
    }

    Rectangle { width: parent.width; height: 1; color: Theme.separator }
}
