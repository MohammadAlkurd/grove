import QtQuick
import QtQuick.Controls.Basic

// Per-invocation activity list: one expandable entry per model dispatch or
// factual harness step. Entries only ever append, so expansion keyed by index
// is stable while streaming.
Column {
    id: list
    property var entries: []
    property var expandedMap: ({})
    // when true, completed steps fold into one expandable summary row — the
    // Devin-style collapsed trail — while a running step stays visible
    property bool collapseCompleted: false
    property bool groupExpanded: false
    spacing: 4
    visible: entries.length > 0

    function folded() {
        if (!collapseCompleted) return false
        const busy = entries.some(e => e.running)
        return !busy && !groupExpanded
    }

    function totalMs() {
        let sum = 0
        for (const e of entries) sum += e.ms || 0
        return sum
    }

    property bool reviewPending: false

    Btn {
        objectName: "invocationGroupToggle"
        visible: list.collapseCompleted && !list.reviewPending
        width: parent.width; start: true
        text: "Worked for " + (list.totalMs() / 1000).toFixed(1) + " s · "
              + list.entries.length + (list.entries.length === 1 ? " step" : " steps")
        trailing: list.groupExpanded ? "chevron-down" : "chevron-right"
        size: 12; height: 20; iconSize: 12; gap: 5; pad: 6
        fill: "transparent"
        ink: app.muted
        onClicked: list.groupExpanded = !list.groupExpanded
    }

    Repeater {
        model: list.folded() ? 0 : list.entries.length
        Column {
            readonly property var modelData: list.entries[index] || ({})
            required property int index
            visible: !list.collapseCompleted || !list.entries.some(e => e.running) || modelData.running
            width: visible ? list.width : 0
            height: visible ? implicitHeight : 0
            spacing: 4
            property bool expanded: list.expandedMap[index] === true
            Btn {
                objectName: "invocationToggle"
                width: parent.width; start: true
                text: (modelData.running ? modelData.label + "…" : modelData.label)
                      + (modelData.ms ? "  ·  " + (modelData.ms / 1000).toFixed(1) + " s" : "")
                      + (modelData.summary && !expanded ? "  ·  " + modelData.summary : "")
                symbol: modelData.running ? "clock-3" : modelData.error ? "x" : "check"
                trailing: parent.expanded ? "chevron-down" : "chevron-right"
                size: 12; height: 20; iconSize: 12; gap: 5; pad: 6
                fill: "transparent"
                ink: modelData.error ? app.sine : app.muted
                onClicked: {
                    const map = list.expandedMap
                    map[index] = !parent.expanded
                    list.expandedMap = Object.assign({}, map)
                }
            }
            Column {
                visible: parent.expanded
                width: parent.width; spacing: 4; leftPadding: 12
                Txt {
                    objectName: "invocationDetail"
                    visible: !!modelData.summary
                    width: parent.width - 12; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: modelData.summary || ""; size: 12; color: app.muted
                }
                Txt {
                    visible: !!modelData.error
                    width: parent.width - 12; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: modelData.error || ""; size: 12; color: app.sine
                }
                Rectangle {
                    visible: !!modelData.thinking
                    width: parent.width - 12
                    height: visible ? Math.min(thinkingBody.implicitHeight + 20, 180) : 0
                    radius: 9; color: app.inset; border.color: app.line
                    Flickable {
                        anchors.fill: parent; anchors.margins: 10
                        clip: true; contentHeight: thinkingBody.implicitHeight
                        boundsBehavior: Flickable.StopAtBounds
                        TextEdit {
                            id: thinkingBody
                            width: parent.width
                            readOnly: true; selectByMouse: true
                            color: app.muted; font.family: app.sans; font.pixelSize: 13
                            wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                            text: modelData.thinking || ""
                        }
                    }
                }
            }
        }
    }
}
