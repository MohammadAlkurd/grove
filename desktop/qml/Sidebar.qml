import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    color: app.dark ? "#111714" : "#F5F6F2"
    readonly property color navHover: app.dark ? app.hover : "#E9ECE6"
    Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: app.line }
    ColumnLayout {
        width: app.sideWidth - 32
        anchors { left: parent.left; leftMargin: 16; top: parent.top; bottom: parent.bottom; bottomMargin: 15 }
        spacing: 0
        RowLayout {
            Layout.preferredHeight: 80
            Layout.leftMargin: 8
            spacing: 9
            Mark { Layout.preferredWidth: 32; Layout.preferredHeight: 32 }
            Txt { text: "Grove"; size: 26; weight: Font.DemiBold; font.family: app.serif; font.letterSpacing: -0.7 }
        }
        Btn {
            Layout.fillWidth: true
            implicitHeight: 43; start: true; pad: 14; curve: 11
            text: "New chat"; symbol: "plus"; hint: "Ctrl N"
            iconSize: 20; ink: app.accentText; fill: app.green; over: app.pressedGreen; gap: 11
            weight: Font.DemiBold
            onClicked: app.newChat()
        }
        Item { implicitHeight: 14 }
        Repeater {
            model: [["Search chats","search","search"],["Library","library","library"],["Memory","waypoints","memory"],["Study goals","target","goals"]]
            Btn {
                required property var modelData
                readonly property bool isMemory: modelData[2] === "memory"
                readonly property bool memoryPending: isMemory && typeof localChat !== "undefined"
                    && localChat.organizer.state.proposal.length > 0
                Layout.fillWidth: true; implicitHeight: app.height > 775 ? 42 : 36
                start: true; gap: 13; pad: 14; text: modelData[0]; symbol: modelData[1]
                hint: modelData[2] === "search" ? "Ctrl K" : ""; over: navHover
                ink: isMemory && app.memoryActive ? app.green : app.ink
                fill: isMemory && app.memoryActive ? app.mint : "transparent"
                weight: isMemory && app.memoryActive ? Font.DemiBold : Font.Normal
                objectName: isMemory ? "sidebarMemory" : ""
                trailing: memoryPending ? "circle-dot" : ""
                onClicked: {
                    if (isMemory) app.openMemory("chat")
                    else app.dialog = modelData[2]
                }
            }
        }
        Rectangle { Layout.fillWidth: true; Layout.topMargin: 15; Layout.bottomMargin: 15; implicitHeight: 1; color: app.line }
        Flickable {
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true; boundsBehavior: Flickable.StopAtBounds
            contentHeight: history.height
            ScrollBar.vertical: ScrollBar { width: 5 }
            Column {
                id: history
                width: parent.width
                spacing: 15
                property bool archiveOpen: false
                Repeater {
                    model: ["Pinned","Recent"]
                    Column {
                        id: section
                        required property int index
                        required property string modelData
                        width: history.width
                        property var indices: {
                            let ids = app.chats.map((chat,i) => i).filter(i =>
                                !app.chats[i].deleted && !app.chats[i].archived
                                && Boolean(app.chats[i].pinned) === (index === 0))
                            return ids.sort((a,b) => a >= 7 || b >= 7 ? b-a : a-b)
                        }
                        visible: indices.length > 0
                        spacing: 2
                        Txt {
                            x: 14; height: 31; text: section.modelData; size: 12
                            color: app.muted; weight: Font.DemiBold
                        }
                        Repeater {
                            model: section.indices
                            Row {
                                required property int modelData
                                width: history.width; spacing: 0
                                property bool selected: app.current === modelData
                                Btn {
                                    width: history.width - manageBtn.width
                                    height: 39; start: true; pad: 13; gap: 10
                                    size: 14; text: app.chats[parent.modelData].title
                                    weight: parent.selected ? Font.DemiBold : Font.Normal
                                    symbol: section.index === 0 ? "pin" : "message-square"
                                    iconSize: 16; ink: parent.selected ? app.green : app.dark ? "#CEDAD3" : "#46524B"
                                    fill: parent.selected ? app.mint : "transparent"
                                    over: parent.selected ? (app.dark ? "#2D5745" : "#D6E6DD") : navHover
                                    onClicked: app.selectChat(parent.modelData)
                                }
                                Btn {
                                    id: manageBtn
                                    objectName: "manageChat-" + parent.modelData
                                    width: 30; height: 39; symbol: "ellipsis"; iconSize: 15
                                    ink: app.muted; fill: "transparent"; over: navHover
                                    tip: "Manage chat"
                                    onClicked: app.manageChat(parent.modelData)
                                }
                            }
                        }
                    }
                }
                Column {
                    width: history.width
                    property var archivedIndices: app.chats.map((chat,i) => i).filter(i => !app.chats[i].deleted && app.chats[i].archived).reverse()
                    visible: archivedIndices.length > 0
                    spacing: 2
                    Btn {
                        objectName: "archivedToggle"
                        width: history.width; height: 31; start: true; pad: 14; gap: 8
                        text: "Archived · " + parent.archivedIndices.length
                        symbol: history.archiveOpen ? "chevron-down" : "chevron-right"
                        iconSize: 13; size: 12; ink: app.muted; weight: Font.DemiBold
                        fill: "transparent"; over: navHover
                        onClicked: history.archiveOpen = !history.archiveOpen
                    }
                    Repeater {
                        model: history.archiveOpen ? parent.archivedIndices : []
                        Row {
                            required property int modelData
                            width: history.width; spacing: 0
                            Btn {
                                objectName: "archivedChat-" + parent.modelData
                                width: history.width - archManage.width
                                height: 36; start: true; pad: 13; gap: 10
                                size: 13; text: app.chats[parent.modelData].title
                                symbol: "message-square"; iconSize: 15
                                ink: app.muted; fill: "transparent"; over: navHover
                                onClicked: {
                                    const i = parent.modelData
                                    app.restoreChat(i)
                                    app.selectChat(i)
                                }
                            }
                            Btn {
                                id: archManage
                                objectName: "manageChat-" + parent.modelData
                                width: 30; height: 36; symbol: "ellipsis"; iconSize: 15
                                ink: app.muted; fill: "transparent"; over: navHover
                                tip: "Manage chat"
                                onClicked: app.manageChat(parent.modelData)
                            }
                        }
                    }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: app.line; Layout.topMargin: 10; Layout.bottomMargin: 14 }
        RowLayout {
            spacing: 11
            Layout.leftMargin: 7
            Rectangle {
                implicitWidth: 36; implicitHeight: 36; radius: 18; color: app.dark ? app.mint : "#DEE6D8"
                Txt { text: "MK"; color: app.green; weight: Font.DemiBold; anchors.centerIn: parent; size: 14 }
            }
            Column {
                Layout.fillWidth: true; spacing: 1
                Txt { text: "Mohammad"; weight: Font.DemiBold; size: 14 }
                Txt { text: app.localOnly ? "Local only" : "Cloud allowed"; size: 12; color: app.muted }
            }
            Btn { symbol: "settings"; iconSize: 19; ink: app.muted; tip: "Settings   Ctrl+,"; onClicked: app.dialog = "settings" }
        }
    }
}
