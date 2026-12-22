import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: panel
    color: app.dark ? "#191F1D" : "#FCFCFA"
    Rectangle { width: 1; height: parent.height; color: app.line }
    component Header: RowLayout {
        property string title
        property string action
        property string hint
        signal clicked()
        width: sections.width
        spacing: 6
        Txt { text: parent.title; size: 15; weight: Font.DemiBold; Layout.fillWidth: true }
        Btn {
            symbol: parent.action; iconSize: 16; tip: parent.hint
            implicitWidth: 28; implicitHeight: 28; ink: app.muted
            onClicked: parent.clicked()
        }
    }
    component Rule: Rectangle { width: sections.width; height: 1; color: app.line }
    Flickable {
        anchors.fill: parent
        boundsBehavior: Flickable.StopAtBounds
        contentHeight: sections.height + 50
        ScrollBar.vertical: ScrollBar { width: 5 }
        Column {
            id: sections
            y: 23; x: panel.width > 300 ? 25 : 20
            width: Math.max(206,panel.width-2*x)
            spacing: app.height > 920 ? 26 : 19
            Txt { text: "Study context"; size: 20; weight: Font.DemiBold; font.letterSpacing: -0.5 }
            Column {
                visible: app.current !== 0
                width: parent.width; spacing: 12
                Txt { text: app.chat.subject; weight: Font.DemiBold; size: 16 }
                Txt { text: "No sources or memories linked to this chat."; width: parent.width; wrapMode: Text.Wrap; color: app.muted }
                Btn { text: "Browse library"; symbol: "library"; fill: app.mint; ink: app.green; onClicked: app.dialog = "library" }
            }
            Column {
                visible: app.current === 0
                width: parent.width
                spacing: 11
                Header { title: "Sources"; action: "arrow-up-right"; hint: "Open library"; onClicked: app.dialog = "library" }
                Repeater {
                    model: app.docs
                    Item {
                        required property int index
                        required property var modelData
                        width: sections.width; height: 56
                        Rectangle { anchors.fill: parent; anchors.margins: -5; radius: 9; visible: hit.containsMouse; color: app.hover }
                        RowLayout {
                            anchors.fill: parent; spacing: 12
                            Rectangle {
                                implicitWidth: 40; implicitHeight: 52; radius: 4; color: modelData.color
                                Canvas {
                                    anchors.fill: parent
                                    onPaint: {
                                        let c = getContext("2d")
                                        c.strokeStyle = modelData.accent
                                        c.lineWidth = 0.65
                                        for (let i=0; i<9; i++) {
                                            c.beginPath(); c.moveTo(0,22+i*2.7)
                                            c.bezierCurveTo(18,10+i*5,26,58-i*4,40,27+i*2)
                                            c.stroke()
                                        }
                                    }
                                }
                                Txt { x: 5; y: 7; text: modelData.label; color: index ? "#6D311F" : "white"; size: 4; weight: Font.Bold }
                                Rectangle { x: 2; width: 1; height: parent.height; color: "#32000000" }
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 4
                                Txt { Layout.fillWidth: true; text: modelData.title; weight: Font.DemiBold; elide: Text.ElideRight }
                                Txt { Layout.fillWidth: true; text: modelData.meta; size: 12; color: app.muted; elide: Text.ElideRight }
                            }
                            Glyph { visible: sections.width > 222; name: "chevron-right"; size: 15; tint: "#89938D" }
                        }
                        MouseArea { id: hit; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: app.showDoc(index) }
                    }
                }
            }
            Rule { visible: app.current === 0 }
            Column {
                visible: app.current === 0
                width: sections.width; spacing: 12
                Header { title: "Memory map"; action: "arrow-up-right"; hint: "Open memory graph"; onClicked: app.showTopic(1) }
                MemoryMap { width: parent.width; height: app.height > 900 ? 216 : 183; onChosen: i => app.showTopic(i) }
                Txt { text: "Sample illustration; the stored memory graph lives in the Memory space"; size: 11; color: app.muted; width: parent.width; wrapMode: Text.Wrap }
            }
            Rule {}
            Column {
                width: parent.width
                spacing: 11
                Header { title: "Study goal"; action: "arrow-up-right"; hint: "Review study goals"; onClicked: app.dialog = "goals" }
                RowLayout {
                    width: parent.width; spacing: 7
                    Glyph { name: "target"; size: 17; tint: app.green }
                    Txt { text: "Trig fundamentals"; weight: Font.Medium; size: 13; Layout.fillWidth: true; elide: Text.ElideRight }
                    Txt { text: app.completed + " / " + app.goals.length; color: app.muted; size: 12 }
                }
                Row {
                    width: parent.width; spacing: 4
                    Repeater {
                        model: app.goals.length
                        Rectangle {
                            required property int index
                            width: (sections.width-16)/5; height: 6; radius: 3
                            color: index < app.completed ? (app.dark ? app.green : "#36876A") : app.line
                        }
                    }
                }
            }
        }
    }
}
