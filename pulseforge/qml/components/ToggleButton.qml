import QtQuick
import QtQuick.Controls

Rectangle {
    id: btn

    property string btnText: ""
    property int preferredWidth: 60
    property bool checked: false

    readonly property color bgCard: Theme.card
    readonly property color borderColor: Theme.raised
    readonly property color accent: Theme.accent
    readonly property color textColor: Theme.text
    readonly property color textDim: Theme.textDim

    width: preferredWidth
    height: 28
    radius: 5
    color: checked ? accent : bgCard
    border.width: 1
    border.color: checked ? accent : borderColor

    Text {
        anchors.centerIn: parent
        text: btn.btnText
        font.pixelSize: Theme.sc(11)
        font.bold: true
        color: checked ? "white" : textDim
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: btn.checked = !btn.checked
    }
}