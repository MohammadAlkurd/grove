import QtQuick
import QtQuick.Controls.Basic

// Devin-style activity timeline: each MODEL STEP is its own expandable row
// (thinking streams inside while live), tool calls are plain one-line rows
// between steps that never expand. Entries only ever append, so expansion
// keyed by index is stable while streaming.
Column {
    id: list
    objectName: "invocationList"
    property var entries: []
    property var expandedMap: ({})
    // when true, completed steps fold into one expandable summary row — the
    // collapsed trail — while a running step stays visible
    property bool collapseCompleted: false
    // unset until the learner clicks: then open while running, folded after
    property var userOpen: undefined
    readonly property bool groupExpanded: userOpen !== undefined ? userOpen
        : reviewPending || entries.some(e => e.running)
    spacing: 3
    visible: entries.length > 0

    function totalMs() {
        let sum = 0
        for (const e of entries) sum += e.ms || 0
        return sum
    }

    function kindOf(entry) {
        if (entry.kind) return entry.kind
        const label = entry.label || ""
        if (label === "Answer") return "answer"
        if (label.indexOf("Step") === 0) return "step"
        return "harness"
    }

    // steps and the answer always open (the body says when a model returned
    // no thinking); harness rows open only when they carry thinking; tool
    // rows never open
    function expandable(entry) {
        const kind = kindOf(entry)
        if (kind === "step" || kind === "answer") return true
        if (kind === "tool") return false
        return !!(entry.thinking || "").length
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
        onClicked: list.userOpen = !list.groupExpanded
    }

    Repeater {
        model: list.collapseCompleted && !list.groupExpanded ? 0 : list.entries.length
        Column {
            readonly property var modelData: list.entries[index] || ({})
            required property int index
            // the repeater model already empties when the group folds
            width: list.width
            height: implicitHeight
            spacing: 2

            readonly property string kind: list.kindOf(modelData)
            readonly property bool isTool: kind === "tool"
            readonly property bool canOpen: list.expandable(modelData)
            property bool expanded: list.expandedMap[index] === true
            property bool everExpanded: false
            onExpandedChanged: if (expanded) everExpanded = true

            Component {
                id: bodyComponent
                Column {
                    width: bodyLoader.width
                    spacing: 4
                    Txt {
                        objectName: "invocationNoThinking"
                        visible: !(modelData.thinking || "").length && !(modelData.detail || "").length
                        x: 26
                        text: "No thinking was returned by this model."
                        size: 12; color: app.sine; textFormat: Text.PlainText
                    }
                    Rectangle {
                        objectName: "invocationDetailBox"
                        visible: !!(modelData.detail || "").length
                        x: 26
                        width: parent.width - 26
                        height: visible ? Math.min(detailBody.implicitHeight + 20, 140) : 0
                        radius: 9; color: app.inset; border.color: app.line
                        Flickable {
                            anchors.fill: parent; anchors.margins: 10
                            clip: true; contentHeight: detailBody.implicitHeight
                            boundsBehavior: Flickable.StopAtBounds
                            TextEdit {
                                id: detailBody
                                width: parent.width
                                readOnly: true; selectByMouse: true
                                color: app.sine; font.family: app.sans; font.pixelSize: 12
                                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                                text: modelData.detail || ""
                            }
                        }
                    }
                    Rectangle {
                        visible: !!(modelData.thinking || "").length
                        x: 26
                        width: parent.width - 26
                        height: visible ? Math.min(thinkingBody.implicitHeight + 20, 180) : 0
                        radius: 9; color: app.inset; border.color: app.line
                        Flickable {
                            anchors.fill: parent; anchors.margins: 10
                            clip: true; contentHeight: thinkingBody.implicitHeight
                            boundsBehavior: Flickable.StopAtBounds
                            TextEdit {
                                id: thinkingBody
                                objectName: "invocationDetail"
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

            // ---------- the row line ----------
            Rectangle {
                width: parent.width
                height: 22
                radius: 6
                color: rowMouse.containsMouse && canOpen ? app.hover : "transparent"

                Glyph {
                    id: statusGlyph
                    x: 4
                    anchors.verticalCenter: parent.verticalCenter
                    size: 12
                    name: modelData.running ? "clock-3" : modelData.error ? "x" : "check"
                    tint: modelData.running ? app.green : modelData.error ? app.sine : app.muted
                    RotationAnimator on rotation {
                        running: !!modelData.running
                        from: 0; to: 360; duration: 1400; loops: Animation.Infinite
                    }
                }
                Txt {
                    id: rowText
                    objectName: "invocationRowText"
                    anchors { left: statusGlyph.right; leftMargin: 7; verticalCenter: parent.verticalCenter }
                    width: Math.min(implicitWidth,
                                    parent.width - statusGlyph.width - durationText.implicitWidth
                                    - (canOpen ? 20 : 6) - 26)
                    elide: Text.ElideRight
                    size: 12; color: modelData.error ? app.sine
                                     : modelData.denied ? app.sine
                                     : modelData.running ? app.ink : app.muted
                    textFormat: Text.PlainText
                    text: {
                        if (!modelData.label) return ""
                        // tool rows stay one line: title, key argument, error —
                        // the result detail is noise; harness rows push their
                        // summary to the muted sub-line below instead
                        let line = modelData.label + (modelData.running ? "…" : "")
                        if (isTool && modelData.arg)
                            line += " · \"" + modelData.arg + "\""
                        if (modelData.denied)
                            line += " · declined"
                        else if (modelData.summary && canOpen)
                            line += "  ·  " + modelData.summary
                        if (modelData.error && isTool)
                            line += "  ·  " + modelData.error
                        return line.replace(/\s+/g, " ")
                    }
                }
                Txt {
                    id: durationText
                    anchors { right: chevronGlyph.visible ? chevronGlyph.left : parent.right
                              rightMargin: chevronGlyph.visible ? 2 : 6; verticalCenter: parent.verticalCenter }
                    visible: !!modelData.ms
                    text: modelData.ms ? ((modelData.ms / 1000).toFixed(1) + " s") : ""
                    size: 11; color: app.muted; textFormat: Text.PlainText
                }
                Glyph {
                    id: chevronGlyph
                    anchors { right: parent.right; rightMargin: 4; verticalCenter: parent.verticalCenter }
                    visible: canOpen
                    size: 11; tint: app.sine
                    name: expanded ? "chevron-down" : "chevron-right"
                }
                MouseArea {
                    id: rowMouse
                    objectName: "invocationToggle"
                    anchors.fill: parent
                    enabled: canOpen
                    hoverEnabled: enabled
                    // tests drive rows like buttons; MouseArea has no click()
                    function click() { clicked(null) }
                    onClicked: {
                        const map = list.expandedMap
                        map[index] = !expanded
                        list.expandedMap = Object.assign({}, map)
                    }
                }
            }

            // ---------- muted detail sub-line on plain harness rows ----------
            Txt {
                objectName: "invocationSubline"
                visible: !canOpen && !isTool && !!modelData.summary
                width: parent.width - 26; x: 26
                maximumLineCount: 2; elide: Text.ElideRight; wrapMode: Text.WrapAnywhere
                text: modelData.summary || ""
                size: 11; color: app.muted; textFormat: Text.PlainText
            }
            // errors on step rows read as their own red sub-line when closed;
            // tool rows carry them inline instead
            Txt {
                visible: !isTool && !!modelData.error && !expanded
                width: parent.width - 26; x: 26
                elide: Text.ElideRight
                text: modelData.error || ""
                size: 11; color: app.sine; textFormat: Text.PlainText
            }

            // ---------- expandable thinking body, lazy-created ----------
            Loader {
                id: bodyLoader
                objectName: "invocationBody"
                width: parent.width
                active: everExpanded
                visible: expanded
                sourceComponent: bodyComponent
            }
        }
    }
}
