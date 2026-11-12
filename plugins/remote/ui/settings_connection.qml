import QtQuick
import Mtee

// Plugins > Remote > Connection: the server address, the user name and the password asked once to
// connect, the connection itself, the name of this computer and the devices of the account, with the
// revoke of a device (asked first in one ConfirmDialog). Built from the rows of Mtee (MTEE 0.3.0):
// Group, FieldRow, ActionRow, TextButton, TagChip and the plugin's PasswordRow, and one ConfirmDialog
// for the revoke. ``workspace`` and ``backend`` are set by the core after loading, so every binding
// reads ``backend`` with a fallback.
Column {
    id: page

    property var workspace
    property var backend
    property string serverText: backend ? backend.serverUrl : ""
    property string userText: backend ? backend.userName : ""
    property string deviceText: backend ? backend.deviceName : ""
    readonly property bool signedIn: backend ? backend.signedIn : false
    readonly property bool busy: backend ? backend.busy : false

    objectName: "remoteSettingsConnection"
    spacing: 8

    function connectNow() {
        page.backend.connectTo(page.serverText, page.userText, passwordRow.text, page.deviceText)
        passwordRow.clear()
    }

    // The one question of this tab: revoke a device. ``pending`` names the device.
    function ask(id, name) {
        confirm.pending = { "kind": "revoke", "id": id }
        confirm.title = "Revoke " + name + "?"
        confirm.text = "That device is signed out of your account at once. It can connect again with your password."
        confirm.buttons = [{ "key": "cancel", "label": "Cancel", "kind": "ghost" },
                           { "key": "confirm", "label": "Revoke", "kind": "danger" }]
        confirm.open()
    }

    Group {
        objectName: "remoteGroupServer"
        title: "Server"
    }

    FieldRow {
        objectName: "remoteServer"
        label: "Server address"
        description: "The address of your MTEE Remote server. It must start with https."
        placeholder: "https://music.example.net"
        value: page.backend ? page.backend.serverUrl : ""
        onEdited: (text) => page.serverText = text
    }

    FieldRow {
        objectName: "remoteUser"
        label: "User name"
        description: "The account you were given on the server."
        value: page.backend ? page.backend.userName : ""
        onEdited: (text) => page.userText = text
    }

    PasswordRow {
        id: passwordRow
        objectName: "remotePassword"
        label: "Password"
        description: "Asked once, to connect. It is never saved on this computer."
        placeholder: "Your password"
        visible: !page.signedIn
    }

    ActionRow {
        objectName: "remoteConnection"
        label: "Connection"
        description: page.signedIn
            ? "Disconnecting signs this computer out and revokes its device key."
            : "Connecting signs this computer in and registers it as a device."
        detail: page.backend ? page.backend.stateText : ""
        actionText: page.signedIn ? "Disconnect" : "Connect"
        actionKind: page.signedIn ? "ghost" : "primary"
        enabledAction: !page.busy
        onAction: page.signedIn ? page.backend.disconnectFromServer() : page.connectNow()
    }

    Group {
        objectName: "remoteGroupComputer"
        title: "This computer"
    }

    FieldRow {
        objectName: "remoteDeviceName"
        label: "Device name"
        description: "How this computer appears in the list of devices on the server."
        value: page.backend ? page.backend.deviceName : ""
        onEdited: (text) => {
            page.deviceText = text
            page.backend.setDeviceName(text)
        }
    }

    Text {
        objectName: "remoteDevicesHeading"
        visible: deviceList.count > 0
        text: "Devices signed in to your account"
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeSmall
    }

    Repeater {
        id: deviceList
        model: page.backend ? page.backend.devices : []

        delegate: Item {
            id: deviceRow
            required property var modelData

            objectName: "remoteDevice"
            width: page.width
            height: 56

            Column {
                anchors.left: parent.left
                anchors.right: revokeButton.left
                anchors.rightMargin: 24
                anchors.verticalCenter: parent.verticalCenter
                spacing: 2

                Row {
                    spacing: 8

                    Text {
                        text: deviceRow.modelData.name
                        color: Theme.textPrimary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeBody
                    }

                    TagChip {
                        objectName: "remoteDeviceCurrent"
                        visible: deviceRow.modelData.current
                        anchors.verticalCenter: parent.verticalCenter
                        text: "This computer"
                        tone: "primary"
                    }
                }

                Text {
                    text: deviceRow.modelData.kindText + " · " + deviceRow.modelData.lastSeen
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }

            TextButton {
                id: revokeButton
                objectName: "remoteRevoke"
                visible: !deviceRow.modelData.current
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: "Revoke"
                kind: "ghost"
                enabledAction: !page.busy
                onClicked: page.ask(deviceRow.modelData.deviceId, deviceRow.modelData.name)
            }
        }
    }

    // The question of ``ask``: nothing is revoked before the danger button is pressed.
    ConfirmDialog {
        id: confirm
        objectName: "remoteConfirm"
        property var pending: ({})
        onAnswered: (key) => {
            const asked = confirm.pending
            confirm.pending = ({})
            if (key !== "confirm" || !page.backend)
                return
            if (asked.kind === "revoke")
                page.backend.revoke(asked.id)
        }
    }
}
