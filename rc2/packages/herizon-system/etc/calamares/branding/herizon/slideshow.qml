import QtQuick 2.0
import calamares.slideshow 1.0

Presentation {
    Rectangle {
        anchors.fill: parent
        color: "#09131e"
        z: -1
    }

    Slide {
        Rectangle {
            anchors.fill: parent
            color: "#101820"
            Column {
                anchors.centerIn: parent
                width: Math.min(parent.width - 48, 560)
                spacing: 24
                Image {
                    anchors.horizontalCenter: parent.horizontalCenter
                    source: "herizon-logo.svg"
                    width: 112
                    height: 112
                    fillMode: Image.PreserveAspectFit
                }
                Text {
                    width: parent.width
                    text: qsTr("Make room for your next idea.")
                    color: "#f4f7f8"
                    font.pixelSize: 26
                    wrapMode: Text.WordWrap
                    horizontalAlignment: Text.AlignHCenter
                }
                Text {
                    width: parent.width
                    text: qsTr("Your installed files, settings and projects stay on disk. Local assistance is available in your session by default. Models load when needed. You can pause assistance in Herizon settings.")
                    color: "#b9c9cf"
                    font.pixelSize: 16
                    wrapMode: Text.WordWrap
                    horizontalAlignment: Text.AlignHCenter
                }
            }
        }
    }
}
