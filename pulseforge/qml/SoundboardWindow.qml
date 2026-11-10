import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import "components"

Window {
    id: sbWindow
    visible: false
    width: Theme.sc(560)
    height: Theme.sc(760)
    minimumWidth: Theme.sc(480)
    minimumHeight: Theme.sc(680)
    title: "PulseForge — Soundboard"
    color: Theme.bg
    flags: Qt.Window | Qt.WindowStaysOnTopHint

    readonly property color bgDark: Theme.bg
    readonly property color bgCard: Theme.card
    readonly property color borderColor: Theme.raised
    readonly property color accent: Theme.accent
    readonly property color accentDim: Theme.accentDeep
    readonly property color textColor: Theme.text
    readonly property color textDim: Theme.textDim
    readonly property color streamGreen: Theme.green
    readonly property color recordRed: Theme.red
    readonly property color trimColor: Theme.trim
    readonly property color publishGold: Theme.gold

    property int currentPage: 0
    // Tab strip model (names are parallel to the backend's pages)
    property var tabNames: []
    property int tabCount: 0
    property string activeTabName: ""
    readonly property int tabChipWidth: 74
    // Tab-delete confirmation overlay state
    property bool showDeleteDialog: false
    property int pendingDeleteIndex: -1
    property string pendingDeleteLabel: ""
    property bool _loading: false
    property string selectedChannel: "game"  // for capture, not "record" toggle
    property var liveWaveform: []
    property var clipWaveform: []
    property bool hasClip: false
    property real clipDuration: 0
    property real trimStart: 0
    property real trimEnd: 0
    property bool clipPlaying: false
    property bool editorMode: false
    // Editor gain (clip level) + live clip indicator state
    property real clipGain: 1.0
    property bool clipClipping: false
    // Master soundboard volume 0.0–1.0 (persisted by the backend)
    property real masterVolume: 1.0
    // Output bus (XOR): aux is always audible in main via the permanent
    // loopback; main mix is an independent add that bites on stream.
    property string outputTarget: "pulseforge_stream"
    property bool mainMix: true
    property bool assignMode: false  // after publish, next slot click assigns
    property string publishedName: ""
    property string clipSource: ""  // source file of the loaded clip ('' = capture)

    // In-app name-collision dialog state
    property bool showCollisionDialog: false
    property string collisionName: ""
    property string collisionSuggestionStem: ""
    property string _pendingPublishName: ""

    // In-app overwrite-confirm dialog state
    property bool showOverwriteDialog: false

    function _basename(path) {
        if (!path) return ""
        var parts = path.split("/")
        return parts[parts.length - 1]
    }

    Component.onCompleted: {
        loadTabs()
        loadSoundboard()
        if (typeof PulseForge !== "undefined") {
            outputTarget = PulseForge.getSoundboardOutput()
            outputCombo.currentIndex = _targetToIndex(outputTarget)
            mainMix = PulseForge.getSoundboardMainMix()
            masterVolume = PulseForge.getSoundboardMasterVolume()
            masterSlider.value = masterVolume
        }
    }

    function _targetToIndex(target) {
        // Legacy names may still arrive from an un-migrated config; they all
        // behave as Stream now (backend migrates them to stream + main mix).
        var map = {"pulseforge_aux": 0, "pulseforge_stream": 1,
                   "pulseforge_gaming": 1, "pulseforge_game": 1,
                   "pulseforge_chat": 1, "pulseforge_media": 1}
        return map[target] !== undefined ? map[target] : 0
    }

    function _indexToTarget(idx) {
        var targets = ["pulseforge_aux", "pulseforge_stream"]
        return targets[idx] || "pulseforge_stream"
    }

    // ─── Publish with in-app collision handling ───
    function attemptPublish(name) {
        if (typeof PulseForge === "undefined") return
        var info = PulseForge.resolvePublishName(name || "")
        if (!info.available) return
        if (info.exists) {
            // Don't clobber — ask in-app what to do
            _pendingPublishName = info.stem
            collisionName = info.name
            collisionSuggestionStem = info.suggestion_stem
            showCollisionDialog = true
        } else {
            doPublish(name || "", false)
        }
    }

    function doPublish(name, overwrite) {
        var path = PulseForge.publishClip(name, overwrite)
        if (path && path.length > 0) {
            var info = PulseForge.getLastPublished()
            publishedName = info.name
            assignMode = true
            editorMode = false
            clipNameInput.text = ""
        }
    }

    function resolveCollision(overwrite) {
        var name = overwrite ? _pendingPublishName : collisionNameInput.text
        showCollisionDialog = false
        doPublish(name, overwrite)
    }

    // View an assigned slot's file in the editor (pencil button)
    function openSlotInEditor(page, index) {
        if (typeof PulseForge === "undefined") return
        if (PulseForge.openSoundFileInEditor(page, index)) {
            loadClipInfo()
            editorMode = true
        }
    }

    // ─── Overwrite the loaded file in place ───
    function doOverwrite() {
        showOverwriteDialog = false
        if (PulseForge.overwriteSourceFile()) {
            loadClipInfo()
            loadSoundboard()
        }
    }

    // Listen for soundboard changes from backend
    Connections {
        target: PulseForge
        function onSoundboardChanged(page) {
            if (page === sbWindow.currentPage) loadSoundboard()
        }
        function onSoundboardTabsChanged() {
            sbWindow.loadTabs()
        }
    }

    function loadSoundboard() {
        if (typeof PulseForge === "undefined") return
        _loading = true
        var slots = PulseForge.getSoundboardSlots(currentPage)
        for (var i = 0; i < 9 && i < slots.length; i++) {
            var btn = gridRepeater.itemAt(i)
            if (btn) {
                btn.slotName = slots[i].name || ""
                btn.slotFile = slots[i].file_path || ""
                btn.isAssigned = slots[i].file_path !== ""
            }
        }
        _loading = false
    }

    // ─── Tab strip helpers ───
    function loadTabs() {
        if (typeof PulseForge === "undefined") return
        tabNames = PulseForge.getSoundboardTabNames()
        tabCount = tabNames.length
        var last = PulseForge.getLastActiveSoundboardTab()
        if (last >= 0 && last < tabCount) currentPage = last
        else if (currentPage >= tabCount) currentPage = Math.max(0, tabCount - 1)
        activeTabName = currentPage < tabCount ? tabNames[currentPage] : ""
        if (tabNameField) {
            tabNameField._renameIndex = currentPage
            tabNameField._renameOriginal = activeTabName
            tabNameField.text = activeTabName
        }
        if (tabFlick) scrollTabIntoView(currentPage)
    }

    function selectTab(index) {
        if (index < 0 || index >= tabCount) return
        if (tabNameField && tabNameField.activeFocus) commitTabName()
        activeTabName = index < tabCount ? tabNames[index] : ""
        currentPage = index
        if (typeof PulseForge !== "undefined") PulseForge.setLastActiveSoundboardTab(index)
        loadSoundboard()
        scrollTabIntoView(index)
    }

    function scrollTabIntoView(index) {
        if (!tabFlick) return
        var step = tabChipWidth + tabRow.spacing
        var x = index * step
        var maxX = Math.max(0, tabFlick.contentWidth - tabFlick.width)
        if (x < tabFlick.contentX) tabFlick.contentX = Math.min(x, maxX)
        else if (x + tabChipWidth > tabFlick.contentX + tabFlick.width)
            tabFlick.contentX = Math.min(x + tabChipWidth - tabFlick.width, maxX)
    }

    function addTab() {
        if (typeof PulseForge === "undefined") return
        var idx = PulseForge.addSoundboardTab()
        loadTabs()
        selectTab(idx)
        scrollTabIntoView(idx)
    }

    function requestDeleteTab(index) {
        if (typeof PulseForge === "undefined") return
        if (index === currentPage) return          // active tab is protected
        if (tabCount <= 3) return                  // never fewer than 3 tabs
        if (!PulseForge.soundboardTabHasSounds(index)
                || PulseForge.getSoundboardDeleteConfirmDisabled()) {
            performDeleteTab(index)                // empty tab deletes silently
        } else {
            pendingDeleteIndex = index
            pendingDeleteLabel = index < tabNames.length ? tabNames[index] : ("Tab " + (index + 1))
            deleteDontAskChk.checked = PulseForge.getSoundboardDeleteConfirmDisabled()
            showDeleteDialog = true
        }
    }

    function confirmDeleteTab() {
        var idx = pendingDeleteIndex
        showDeleteDialog = false
        pendingDeleteIndex = -1
        performDeleteTab(idx)
    }

    // Only unbinds slots — MP3 files on disk are never touched.
    function performDeleteTab(index) {
        if (index < 0 || typeof PulseForge === "undefined") return
        if (!PulseForge.deleteSoundboardTab(index)) return
        loadTabs()
        selectTab(Math.min(index, tabCount - 1))
    }

    function commitTabName() {
        if (typeof PulseForge === "undefined" || !tabNameField) return
        var idx = tabNameField._renameIndex
        if (idx < 0 || idx >= tabNames.length) return
        var typed = tabNameField.text
        if (typed === tabNameField._renameOriginal) return   // nothing changed
        var finalName = PulseForge.renameSoundboardTab(idx, typed)
        tabNames = PulseForge.getSoundboardTabNames()
        tabNameField._renameOriginal = finalName
        if (idx === currentPage) {
            activeTabName = finalName
            tabNameField.text = finalName
        }
    }

    function loadClipInfo() {
        if (typeof PulseForge === "undefined") return
        var info = PulseForge.getClipInfo()
        hasClip = info.available
        clipDuration = info.duration || 0
        trimStart = info.trim_start || 0
        trimEnd = info.trim_end || 0
        clipGain = info.gain !== undefined ? info.gain : 1.0
        clipClipping = info.clipping === true
        clipSource = PulseForge.getCurrentClipSource()
        if (hasClip) {
            clipWaveform = PulseForge.getClipWaveform()
            clipEditorCanvas.requestPaint()
        }
    }

    // dB of a gain/percent value: 20*log10(pct/100)
    function gainDbText(pct) {
        if (pct <= 0) return "-inf dB"
        var db = 20 * Math.log(pct / 100) / Math.LN10
        return (db >= 0 ? "+" : "") + db.toFixed(1) + " dB"
    }

    // Push the current gain to the backend and refresh the readout/waveform.
    function applyClipGain(g) {
        if (typeof PulseForge === "undefined") return
        clipGain = g
        PulseForge.setClipGain(g)
        var st = PulseForge.getClipClipState()
        clipClipping = st.clipping === true
        clipEditorCanvas.requestPaint()
    }

    onVisibleChanged: {
        if (visible) loadSoundboard()
        else editorMode = false
    }

    // Timer for clip playing state
    Timer {
        id: playTimer
        interval: 200
        repeat: true
        onTriggered: {
            if (typeof PulseForge !== "undefined") {
                clipPlaying = PulseForge.isClipPlaying()
                if (!clipPlaying) stop()
            }
        }
    }

    // Live waveform refresh — always running when window is visible
    Timer {
        id: liveWaveformTimer
        interval: 100
        running: sbWindow.visible && !editorMode
        repeat: true
        onTriggered: {
            if (typeof PulseForge !== "undefined") {
                liveWaveform = PulseForge.getChannelWaveform(selectedChannel)
                liveWaveformCanvas.requestPaint()
                // Update REC indicator state
                recState = PulseForge.isRecordingEnabled() && PulseForge.isChannelRecording(selectedChannel)
            }
        }
    }

    // REC indicator state (updated by timer, not direct slot binding)
    property bool recState: false

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        // ─── Header ───
        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Text {
                text: editorMode ? "🔊 Soundboard ← Clip Editor" : "🔊 Soundboard"
                font.pixelSize: Theme.sc(15)
                font.bold: true
                color: sbWindow.accent
            }
            Item { Layout.fillWidth: true }

            // Editor toggle (only visible when clip exists)
            Button {
                text: editorMode ? "← Back to Grid" : "Clip Editor →"
                visible: hasClip
                flat: true
                height: 24
                contentItem: Text {
                    text: parent.text
                    font.pixelSize: Theme.sc(10)
                    font.bold: true
                    color: parent.pressed ? sbWindow.accent : sbWindow.accentDim
                    anchors.fill: parent
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
                background: Rectangle {
                    color: sbWindow.bgCard
                    border.color: sbWindow.borderColor
                    border.width: 1
                    radius: 5
                    implicitHeight: 24
                    implicitWidth: 90
                }
                onClicked: {
                    editorMode = !editorMode
                    if (editorMode) loadClipInfo()
                }
            }

            Button {
                text: "Close"
                flat: true
                height: 24
                contentItem: Text {
                    text: parent.text
                    font.pixelSize: Theme.sc(11)
                    font.bold: true
                    color: parent.pressed ? sbWindow.accent : sbWindow.textDim
                    anchors.fill: parent
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
                background: Rectangle {
                    color: parent.pressed ? Theme.cardHover : sbWindow.bgCard
                    border.color: sbWindow.borderColor
                    border.width: 1
                    radius: 5
                    implicitHeight: 24
                    implicitWidth: 56
                }
                onClicked: sbWindow.hide()
            }
        }

        // ═══════════════════════════════════════════════════
        // GRID VIEW (soundboard + always-on recording)
        // ═══════════════════════════════════════════════════
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 8
            visible: !editorMode

            // ─── Assign mode banner ───
            Rectangle {
                Layout.fillWidth: true
                height: 32
                radius: 5
                color: Theme.goldSurface
                border.width: 1
                border.color: sbWindow.publishGold
                visible: assignMode

                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 6

                    Text {
                        text: "📎 '" + publishedName + "' — click a slot to assign, or"
                        font.pixelSize: Theme.sc(11)
                        color: sbWindow.publishGold
                        Layout.fillWidth: true
                    }

                    Button {
                        text: "Cancel"
                        flat: true
                        height: 20
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(9)
                            color: sbWindow.textDim
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: sbWindow.bgDark
                            border.color: sbWindow.borderColor
                            border.width: 1
                            radius: 3
                            implicitHeight: 20
                            implicitWidth: 50
                        }
                        onClicked: {
                            assignMode = false
                            PulseForge.clearPublished()
                        }
                    }
                }
            }

            // ─── Tabs (scrollable strip) ───
            RowLayout {
                Layout.fillWidth: true
                spacing: 4

                // Left arrow
                Rectangle {
                    width: 20
                    height: 28
                    radius: 4
                    color: tabLeftMA.containsMouse ? sbWindow.bgCard : sbWindow.bgDark
                    border.width: 1
                    border.color: sbWindow.borderColor
                    opacity: tabFlick.contentX > 0 ? 1.0 : 0.35

                    Text {
                        anchors.centerIn: parent
                        text: "‹"
                        font.pixelSize: Theme.sc(14)
                        font.bold: true
                        color: sbWindow.textDim
                    }
                    MouseArea {
                        id: tabLeftMA
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: tabFlick.contentX = Math.max(
                            0, tabFlick.contentX - (sbWindow.tabChipWidth + tabRow.spacing))
                    }
                }

                // Scrollable chip row with faded edges
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 28
                    color: "transparent"
                    clip: true

                    Flickable {
                        id: tabFlick
                        anchors.fill: parent
                        contentWidth: tabRow.implicitWidth
                        contentHeight: height
                        boundsBehavior: Flickable.StopAtBounds
                        flickableDirection: Flickable.HorizontalFlick
                        pixelAligned: true
                        clip: true
                        ScrollBar.horizontal: ScrollBar {
                            id: tabScrollBar
                            policy: ScrollBar.AsNeeded
                            height: 3
                            anchors.bottom: parent.bottom
                        }

                        Row {
                            id: tabRow
                            spacing: 4

                            Repeater {
                                id: tabRepeater
                                model: sbWindow.tabNames

                                Rectangle {
                                    id: tabChip
                                    width: sbWindow.tabChipWidth
                                    height: 28
                                    radius: 5
                                    color: sbWindow.currentPage === index ? sbWindow.accent : sbWindow.bgCard
                                    border.width: 1
                                    border.color: sbWindow.currentPage === index ? sbWindow.accent : sbWindow.borderColor

                                    property bool _hovered: tabChipMA.containsMouse || tabXMA.containsMouse
                                    // X is hidden on the active tab and when only 3 tabs remain
                                    property bool _canDelete: sbWindow.tabCount > 3
                                                            && sbWindow.currentPage !== index

                                    Text {
                                        anchors.left: parent.left
                                        anchors.right: parent.right
                                        anchors.leftMargin: 6
                                        anchors.rightMargin: tabChip._canDelete ? 15 : 6
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: modelData
                                        font.pixelSize: Theme.sc(11)
                                        font.bold: sbWindow.currentPage === index
                                        color: sbWindow.currentPage === index ? "white" : sbWindow.textDim
                                        elide: Text.ElideRight
                                        horizontalAlignment: Text.AlignHCenter
                                    }

                                    MouseArea {
                                        id: tabChipMA
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: sbWindow.selectTab(index)
                                    }

                                    // X — hover-reveal, hidden on active tab / at 3 tabs
                                    Rectangle {
                                        visible: tabChip._canDelete && tabChip._hovered
                                        anchors.top: parent.top
                                        anchors.right: parent.right
                                        anchors.topMargin: 2
                                        anchors.rightMargin: 2
                                        width: 14
                                        height: 14
                                        radius: 7
                                        color: tabXMA.containsMouse ? Theme.red : Theme.inset
                                        border.width: 1
                                        border.color: tabXMA.containsMouse ? Theme.red : Theme.insetHi
                                        z: 10

                                        Text {
                                            anchors.centerIn: parent
                                            text: "✕"
                                            font.pixelSize: Theme.sc(8)
                                            font.bold: true
                                            color: tabXMA.containsMouse ? "white" : Theme.textDim
                                        }
                                        MouseArea {
                                            id: tabXMA
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: sbWindow.requestDeleteTab(index)
                                        }
                                    }
                                }
                            }

                            // "+" — at the end of the list; hidden at 16 tabs
                            Rectangle {
                                width: 28
                                height: 28
                                radius: 5
                                visible: sbWindow.tabCount < 16
                                color: addMA.containsMouse ? sbWindow.bgCard : sbWindow.bgDark
                                border.width: 1
                                border.color: sbWindow.borderColor

                                Text {
                                    anchors.centerIn: parent
                                    text: "+"
                                    font.pixelSize: Theme.sc(15)
                                    font.bold: true
                                    color: addMA.containsMouse ? sbWindow.accent : sbWindow.textDim
                                }
                                MouseArea {
                                    id: addMA
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: sbWindow.addTab()
                                }
                            }
                        }
                    }

                    // Faded edge gradients
                    Rectangle {
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: 14
                        visible: tabFlick.contentX > 0
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0.0; color: sbWindow.bgDark }
                            GradientStop { position: 1.0; color: "transparent" }
                        }
                    }
                    Rectangle {
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: 14
                        visible: tabFlick.contentX < (tabFlick.contentWidth - tabFlick.width)
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0.0; color: "transparent" }
                            GradientStop { position: 1.0; color: sbWindow.bgDark }
                        }
                    }
                }

                // Right arrow
                Rectangle {
                    width: 20
                    height: 28
                    radius: 4
                    color: tabRightMA.containsMouse ? sbWindow.bgCard : sbWindow.bgDark
                    border.width: 1
                    border.color: sbWindow.borderColor
                    opacity: tabFlick.contentX < (tabFlick.contentWidth - tabFlick.width) ? 1.0 : 0.35

                    Text {
                        anchors.centerIn: parent
                        text: "›"
                        font.pixelSize: Theme.sc(14)
                        font.bold: true
                        color: sbWindow.textDim
                    }
                    MouseArea {
                        id: tabRightMA
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: tabFlick.contentX = Math.min(
                            Math.max(0, tabFlick.contentWidth - tabFlick.width),
                            tabFlick.contentX + (sbWindow.tabChipWidth + tabRow.spacing))
                    }
                }
            }

            // ─── Rename label (directly above the 3x3 grid) ───
            TextField {
                id: tabNameField
                Layout.fillWidth: true
                height: 26
                font.pixelSize: Theme.sc(11)
                color: sbWindow.textColor
                placeholderText: "Tab name"
                maximumLength: 24
                selectByMouse: true
                verticalAlignment: TextInput.AlignVCenter
                placeholderTextColor: sbWindow.textDim

                // Bookkeeping for commit-on-Enter / focus-out
                property int _renameIndex: -1
                property string _renameOriginal: ""

                background: Rectangle {
                    color: sbWindow.bgDark
                    border.color: tabNameField.activeFocus ? sbWindow.accent : sbWindow.borderColor
                    border.width: 1
                    radius: 5
                }

                // Keep in sync with the active tab
                Connections {
                    target: sbWindow
                    function onActiveTabNameChanged() {
                        if (tabNameField.activeFocus) return
                        tabNameField._renameIndex = sbWindow.currentPage
                        tabNameField._renameOriginal = sbWindow.activeTabName
                        tabNameField.text = sbWindow.activeTabName
                    }
                }

                onActiveFocusChanged: {
                    if (activeFocus) {
                        _renameIndex = sbWindow.currentPage
                        _renameOriginal = sbWindow.activeTabName
                    } else {
                        sbWindow.commitTabName()
                    }
                }
                Keys.onReturnPressed: {
                    sbWindow.commitTabName()
                    focus = false
                }
                Keys.onEnterPressed: {
                    sbWindow.commitTabName()
                    focus = false
                }
            }

            // ─── Output target selector ───
            RowLayout {
                Layout.fillWidth: true
                spacing: 6

                Text {
                    text: "Output:"
                    font.pixelSize: Theme.sc(10)
                    color: sbWindow.textDim
                }

                ComboBox {
                    id: outputCombo
                    Layout.fillWidth: true
                    model: ["Aux", "Stream"]
                    font.pixelSize: Theme.sc(10)
                    onActivated: {
                        var target = _indexToTarget(currentIndex)
                        sbWindow.outputTarget = target
                        if (typeof PulseForge !== "undefined")
                            PulseForge.setSoundboardOutput(target)
                    }
                }

                // Main mix: independent add on top of the target (green on /
                // red off). Only audible on Stream — Aux is always in main.
                CheckBox {
                    id: mainMixChk
                    text: "Main mix"
                    font.pixelSize: Theme.sc(10)
                    checked: sbWindow.mainMix
                    onToggled: {
                        sbWindow.mainMix = checked
                        if (typeof PulseForge !== "undefined")
                            PulseForge.setSoundboardMainMix(checked)
                    }
                    indicator: Rectangle {
                        implicitWidth: 14
                        implicitHeight: 14
                        x: mainMixChk.leftPadding
                        y: mainMixChk.topPadding + mainMixChk.availableHeight / 2 - height / 2
                        radius: 7
                        color: mainMixChk.checked ? Theme.green : Theme.red
                        border.width: 1
                        border.color: mainMixChk.checked ? Theme.green : Theme.red
                    }
                    contentItem: Text {
                        text: mainMixChk.text
                        font: mainMixChk.font
                        color: sbWindow.textDim
                        leftPadding: mainMixChk.indicator.width + 4
                        verticalAlignment: Text.AlignVCenter
                    }
                }
            }

            // ─── 3x3 Grid ───
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                radius: 8
                color: sbWindow.bgCard
                border.width: 1
                border.color: assignMode ? sbWindow.publishGold : sbWindow.borderColor

                GridLayout {
                    anchors.fill: parent
                    anchors.margins: 10
                    columns: 3
                    rows: 3
                    columnSpacing: 8
                    rowSpacing: 8

                    Repeater {
                        id: gridRepeater
                        model: 9

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            radius: 8
                            color: {
                                if (assignMode) return Theme.goldSurface
                                return isAssigned ? Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.12) : sbWindow.bgDark
                            }
                            border.width: assignMode ? 2 : 1
                            border.color: {
                                if (assignMode) return sbWindow.publishGold
                                return isAssigned ? sbWindow.accent : sbWindow.borderColor
                            }

                            property string slotName: ""
                            property string slotFile: ""
                            property bool isAssigned: false

                            // Clear button (top-right corner, only for assigned slots)
                            Rectangle {
                                visible: isAssigned && !assignMode
                                anchors.top: parent.top
                                anchors.right: parent.right
                                anchors.topMargin: 2
                                anchors.rightMargin: 2
                                width: 16
                                height: 16
                                radius: 8
                                color: clearMA.containsMouse ? Theme.red : Theme.inset
                                border.width: 1
                                border.color: clearMA.containsMouse ? Theme.red : Theme.insetHi
                                z: 10

                                Text {
                                    anchors.centerIn: parent
                                    text: "✕"
                                    font.pixelSize: Theme.sc(9)
                                    font.bold: true
                                    color: clearMA.containsMouse ? "white" : Theme.textDim
                                }

                                MouseArea {
                                    id: clearMA
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        PulseForge.clearSoundSlot(sbWindow.currentPage, index)
                                        loadSoundboard()
                                    }
                                }
                            }

                            // Pencil button (bottom-right corner, only for assigned slots)
                            Rectangle {
                                visible: isAssigned && !assignMode
                                anchors.bottom: parent.bottom
                                anchors.right: parent.right
                                anchors.bottomMargin: 2
                                anchors.rightMargin: 2
                                width: 16
                                height: 16
                                radius: 8
                                color: pencilMA.containsMouse ? sbWindow.accentDim : Theme.inset
                                border.width: 1
                                border.color: pencilMA.containsMouse ? sbWindow.accent : Theme.insetHi
                                z: 10

                                Text {
                                    anchors.centerIn: parent
                                    text: "✎"
                                    font.pixelSize: Theme.sc(9)
                                    font.bold: true
                                    color: pencilMA.containsMouse ? "white" : Theme.textDim
                                }

                                MouseArea {
                                    id: pencilMA
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: sbWindow.openSlotInEditor(sbWindow.currentPage, index)
                                }
                            }

                            ColumnLayout {
                                anchors.fill: parent
                                anchors.margins: 8
                                spacing: 2

                                Text {
                                    text: isAssigned ? slotName : (assignMode ? "→ Assign here" : "Empty")
                                    font.pixelSize: Theme.sc(11)
                                    font.bold: isAssigned || assignMode
                                    color: assignMode ? sbWindow.publishGold : (isAssigned ? sbWindow.textColor : sbWindow.textDim)
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    horizontalAlignment: Text.AlignHCenter
                                }

                                Text {
                                    text: isAssigned ? "▶" : (assignMode ? "📎" : "+")
                                    font.pixelSize: Theme.sc(24)
                                    color: assignMode ? sbWindow.publishGold : (isAssigned ? sbWindow.accent : sbWindow.textDim)
                                    Layout.alignment: Qt.AlignHCenter
                                }

                                Text {
                                    text: index + 1
                                    font.pixelSize: Theme.sc(8)
                                    color: sbWindow.textDim
                                    Layout.alignment: Qt.AlignHCenter | Qt.AlignBottom
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                pressAndHoldInterval: 400

                                onClicked: {
                                    if (assignMode) {
                                        // Assign published clip to this slot
                                        if (PulseForge.assignPublishedClip(sbWindow.currentPage, index)) {
                                            assignMode = false
                                            loadSoundboard()
                                        }
                                    } else if (isAssigned) {
                                        PulseForge.playSound(sbWindow.currentPage, index)
                                    }
                                }
                                onPressAndHold: {
                                    if (!assignMode) {
                                        PulseForge.openSoundFileDialog(sbWindow.currentPage, index)
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // ─── Master Volume (below the 3x3 grid) ───
            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Text {
                    text: "Master"
                    font.pixelSize: Theme.sc(11)
                    font.bold: true
                    color: sbWindow.textDim
                }

                Slider {
                    id: masterSlider
                    Layout.fillWidth: true
                    from: 0
                    to: 100
                    stepSize: 1
                    value: sbWindow.masterVolume * 100
                    onMoved: {
                        sbWindow.masterVolume = value / 100
                        if (typeof PulseForge !== "undefined")
                            PulseForge.setSoundboardMasterVolume(sbWindow.masterVolume)
                    }
                }

                Text {
                    text: Math.round(masterSlider.value) + "%"
                    font.pixelSize: Theme.sc(10)
                    color: sbWindow.accent
                    font.family: "monospace"
                    Layout.preferredWidth: 40
                    horizontalAlignment: Text.AlignRight
                }
            }

            // ─── Always-on recording section ───
            Rectangle {
                Layout.fillWidth: true
                radius: 8
                color: sbWindow.bgCard
                border.width: 1
                border.color: sbWindow.borderColor
                implicitHeight: recordColumn.implicitHeight + 20

                ColumnLayout {
                    id: recordColumn
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 6

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6

                        Text {
                            text: "Live Recording (15s ring buffer)"
                            font.pixelSize: Theme.sc(12)
                            font.bold: true
                            color: sbWindow.textDim
                            Layout.fillWidth: true
                        }

                        // Recording toggle switch
                        Switch {
                            checked: typeof PulseForge !== "undefined" && PulseForge.isRecordingEnabled()
                            onToggled: {
                                if (typeof PulseForge !== "undefined") {
                                    PulseForge.setRecordingEnabled(checked)
                                }
                            }

                            indicator: Rectangle {
                                implicitWidth: 36
                                implicitHeight: 16
                                x: parent.leftPadding
                                y: parent.topPadding + parent.availableHeight / 2 - height / 2
                                radius: 8
                                color: parent.checked ? sbWindow.streamGreen : Theme.insetHi
                                border.width: 1
                                border.color: parent.checked ? Theme.greenFill : sbWindow.borderColor

                                Rectangle {
                                    x: parent.parent.checked ? 20 : 2
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 12
                                    height: 12
                                    radius: 6
                                    color: "white"
                                    Behavior on x { NumberAnimation { duration: 100 } }
                                }
                            }

                            contentItem: Text {
                                text: parent.checked ? "ON" : "OFF"
                                font.pixelSize: Theme.sc(9)
                                font.bold: true
                                color: parent.checked ? sbWindow.streamGreen : sbWindow.textDim
                                leftPadding: 40
                                verticalAlignment: Text.AlignVCenter
                            }
                        }

                        // Always-on REC indicator
                        // REC indicator (pulsing dot + text)
                        // Uses recState property updated by liveWaveformTimer
                        Rectangle {
                            width: 8
                            height: 8
                            radius: 4
                            color: sbWindow.recordRed
                            anchors.verticalCenter: parent.verticalCenter
                            visible: sbWindow.recState

                            SequentialAnimation on opacity {
                                running: sbWindow.recState
                                loops: Animation.Infinite
                                NumberAnimation { to: 0.3; duration: 600 }
                                NumberAnimation { to: 1.0; duration: 600 }
                            }
                        }

                        Text {
                            text: "● REC"
                            font.pixelSize: Theme.sc(10)
                            font.bold: true
                            color: sbWindow.recordRed
                            visible: sbWindow.recState
                        }
                    }

                    // Channel selector (which channel to monitor/capture)
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 4

                        Repeater {
                            model: ["game", "chat", "media", "aux", "mic"]

                            Rectangle {
                                Layout.fillWidth: true
                                height: 26
                                radius: 4
                                color: sbWindow.selectedChannel === modelData ? sbWindow.accentDim : sbWindow.bgDark
                                border.width: 1
                                border.color: sbWindow.selectedChannel === modelData ? sbWindow.accent : sbWindow.borderColor

                                Text {
                                    anchors.centerIn: parent
                                    text: modelData.charAt(0).toUpperCase() + modelData.slice(1)
                                    font.pixelSize: Theme.sc(10)
                                    font.bold: sbWindow.selectedChannel === modelData
                                    color: sbWindow.selectedChannel === modelData ? "white" : sbWindow.textDim
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: sbWindow.selectedChannel = modelData
                                }
                            }
                        }
                    }

                    // Live waveform
                    Rectangle {
                        Layout.fillWidth: true
                        height: 70
                        radius: 4
                        color: sbWindow.bgDark
                        border.width: 1
                        border.color: sbWindow.borderColor

                        Canvas {
                            id: liveWaveformCanvas
                            anchors.fill: parent
                            anchors.margins: 2

                            onPaint: {
                                var ctx = getContext("2d")
                                ctx.fillStyle = Theme.bg
                                ctx.fillRect(0, 0, width, height)
                                var peaks = sbWindow.liveWaveform
                                if (peaks.length === 0) {
                                    ctx.strokeStyle = Theme.raised
                                    ctx.lineWidth = 1
                                    ctx.beginPath()
                                    ctx.moveTo(0, height / 2)
                                    ctx.lineTo(width, height / 2)
                                    ctx.stroke()
                                    ctx.fillStyle = Theme.textDim
                                    ctx.font = "10px monospace"
                                    ctx.fillText("Waiting for audio...", 10, height / 2 + 4)
                                    return
                                }
                                var barWidth = width / peaks.length
                                var mid = height / 2
                                for (var i = 0; i < peaks.length; i++) {
                                    var x = i * barWidth
                                    var peakH = peaks[i].peak * mid
                                    var rmsH = peaks[i].rms * mid
                                    ctx.fillStyle = Theme.accentDeep
                                    ctx.fillRect(x, mid - rmsH, barWidth - 1, rmsH * 2)
                                    ctx.fillStyle = Theme.accent
                                    ctx.fillRect(x, mid - peakH, barWidth - 1, peakH * 2)
                                }
                                ctx.strokeStyle = Theme.raised
                                ctx.lineWidth = 1
                                ctx.beginPath()
                                ctx.moveTo(0, mid)
                                ctx.lineTo(width, mid)
                                ctx.stroke()
                            }
                        }
                    }

                    // Capture button
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6

                        Button {
                            text: "Capture Clip (15s)"
                            enabled: sbWindow.recState
                            height: 32
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(12)
                                font.bold: true
                                color: parent.enabled ? sbWindow.accent : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: sbWindow.bgDark
                                border.color: sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 32
                                implicitWidth: 130
                            }
                            onClicked: {
                                PulseForge.captureClip(selectedChannel)
                                loadClipInfo()
                                editorMode = true
                            }
                        }

                        Item { Layout.fillWidth: true }

                        Text {
                            text: hasClip ? "Clip ready →" : ""
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.streamGreen
                            visible: hasClip
                        }
                    }
                }
            }
        }

        // ═══════════════════════════════════════════════════
        // CLIP EDITOR VIEW
        // ═══════════════════════════════════════════════════
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 8
            visible: editorMode

            // ─── Waveform display with trim handles ───
            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                radius: 8
                color: sbWindow.bgCard
                border.width: 1
                border.color: sbWindow.borderColor

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 6

                    // Info bar
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        Text {
                            text: "Waveform Editor"
                            font.pixelSize: Theme.sc(12)
                            font.bold: true
                            color: sbWindow.textDim
                        }

                        // Source-file badge (only when editing a loaded file)
                        Text {
                            text: "Source: " + sbWindow._basename(sbWindow.clipSource)
                            visible: sbWindow.clipSource !== ""
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.accent
                            elide: Text.ElideRight
                            Layout.maximumWidth: 200
                        }

                        Item { Layout.fillWidth: true }

                        Text {
                            text: {
                                if (!hasClip) return "No clip"
                                var ts = trimStart.toFixed(2)
                                var te = trimEnd.toFixed(2)
                                var td = (trimEnd - trimStart).toFixed(2)
                                return ts + "s — " + te + "s (" + td + "s)"
                            }
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.textColor
                            font.family: "monospace"
                        }
                    }

                    // Waveform canvas with trim overlays
                    Item {
                        id: waveformContainer
                        Layout.fillWidth: true
                        Layout.fillHeight: true

                        Canvas {
                            id: clipEditorCanvas
                            anchors.fill: parent
                            onPaint: {
                                var ctx = getContext("2d")
                                var w = width, h = height
                                ctx.fillStyle = Theme.bg
                                ctx.fillRect(0, 0, w, h)

                                var peaks = sbWindow.clipWaveform
                                if (peaks.length === 0) {
                                    ctx.strokeStyle = Theme.raised
                                    ctx.lineWidth = 1
                                    ctx.beginPath()
                                    ctx.moveTo(0, h / 2)
                                    ctx.lineTo(w, h / 2)
                                    ctx.stroke()
                                    ctx.fillStyle = Theme.textDim
                                    ctx.font = "12px monospace"
                                    ctx.fillText("No clip captured", 10, h / 2 + 4)
                                    return
                                }

                                var barWidth = w / peaks.length
                                var mid = h / 2

                                // Scale bars by the editor gain (live redraw as
                                // the slider moves); clamp so boosted bars never
                                // overflow the canvas half-height.
                                var gain = sbWindow.clipGain

                                for (var i = 0; i < peaks.length; i++) {
                                    var x = i * barWidth
                                    var peakH = Math.min(mid, peaks[i].peak * gain * mid)
                                    var rmsH = Math.min(mid, peaks[i].rms * gain * mid)

                                    var frac = i / peaks.length
                                    var timePos = frac * sbWindow.clipDuration
                                    var inTrim = timePos >= sbWindow.trimStart && timePos <= sbWindow.trimEnd

                                    ctx.fillStyle = inTrim ? Theme.greenFill : Theme.textFaint
                                    ctx.fillRect(x, mid - rmsH, barWidth - 1, rmsH * 2)

                                    ctx.fillStyle = inTrim ? Theme.green : Qt.darker(Theme.textFaint, 1.3)
                                    ctx.fillRect(x, mid - peakH, barWidth - 1, peakH * 2)
                                }

                                ctx.strokeStyle = Theme.raised
                                ctx.lineWidth = 1
                                ctx.beginPath()
                                ctx.moveTo(0, mid)
                                ctx.lineTo(w, mid)
                                ctx.stroke()

                                var trimX1 = (sbWindow.trimStart / sbWindow.clipDuration) * w
                                var trimX2 = (sbWindow.trimEnd / sbWindow.clipDuration) * w

                                ctx.fillStyle = "rgba(0, 0, 0, 0.5)"
                                ctx.fillRect(0, 0, trimX1, h)
                                ctx.fillRect(trimX2, 0, w - trimX2, h)

                                ctx.strokeStyle = Theme.trim
                                ctx.lineWidth = 2
                                ctx.beginPath()
                                ctx.moveTo(trimX1, 0)
                                ctx.lineTo(trimX1, h)
                                ctx.moveTo(trimX2, 0)
                                ctx.lineTo(trimX2, h)
                                ctx.stroke()

                                ctx.fillStyle = Theme.trim
                                ctx.beginPath()
                                ctx.moveTo(trimX1 - 6, 0)
                                ctx.lineTo(trimX1 + 6, 0)
                                ctx.lineTo(trimX1, 10)
                                ctx.closePath()
                                ctx.fill()
                                ctx.beginPath()
                                ctx.moveTo(trimX2 - 6, 0)
                                ctx.lineTo(trimX2 + 6, 0)
                                ctx.lineTo(trimX2, 10)
                                ctx.closePath()
                                ctx.fill()
                            }

                            MouseArea {
                                id: trimDragArea
                                anchors.fill: parent
                                hoverEnabled: true
                                property string draggingHandle: ""

                                onPressed: function(mouse) {
                                    var w = width
                                    var trimX1 = (sbWindow.trimStart / sbWindow.clipDuration) * w
                                    var trimX2 = (sbWindow.trimEnd / sbWindow.clipDuration) * w
                                    if (Math.abs(mouse.x - trimX1) < 12) {
                                        draggingHandle = "start"
                                    } else if (Math.abs(mouse.x - trimX2) < 12) {
                                        draggingHandle = "end"
                                    } else if (mouse.x > trimX1 && mouse.x < trimX2) {
                                        PulseForge.playClipPreview()
                                        playTimer.start()
                                    }
                                }

                                onReleased: { draggingHandle = "" }

                                onPositionChanged: function(mouse) {
                                    if (draggingHandle === "") return
                                    var w = width
                                    var timePos = (mouse.x / w) * sbWindow.clipDuration
                                    timePos = Math.max(0, Math.min(sbWindow.clipDuration, timePos))
                                    if (draggingHandle === "start") {
                                        sbWindow.trimStart = Math.min(timePos, sbWindow.trimEnd - 0.05)
                                    } else if (draggingHandle === "end") {
                                        sbWindow.trimEnd = Math.max(timePos, sbWindow.trimStart + 0.05)
                                    }
                                    PulseForge.setClipTrim(sbWindow.trimStart, sbWindow.trimEnd)
                                    clipEditorCanvas.requestPaint()
                                }
                            }
                        }
                    }

                    // Time axis
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 0

                        Text {
                            text: "0.0s"
                            font.pixelSize: Theme.sc(8)
                            color: sbWindow.textDim
                            font.family: "monospace"
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: (clipDuration / 2).toFixed(1) + "s"
                            font.pixelSize: Theme.sc(8)
                            color: sbWindow.textDim
                            font.family: "monospace"
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: clipDuration.toFixed(1) + "s"
                            font.pixelSize: Theme.sc(8)
                            color: sbWindow.textDim
                            font.family: "monospace"
                        }
                    }

                    // ─── Trim sliders ───
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        Text {
                            text: "Start"
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.textDim
                        }

                        Slider {
                            id: trimStartSlider
                            Layout.fillWidth: true
                            from: 0
                            to: clipDuration
                            value: trimStart
                            onValueChanged: {
                                if (trimStartSlider.pressed || trimStartSlider.activeFocus) {
                                    sbWindow.trimStart = Math.min(value, sbWindow.trimEnd - 0.05)
                                    PulseForge.setClipTrim(sbWindow.trimStart, sbWindow.trimEnd)
                                    clipEditorCanvas.requestPaint()
                                }
                            }
                            Behavior on value { NumberAnimation { duration: 50 } }
                        }

                        Text {
                            text: trimStart.toFixed(2) + "s"
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.trimColor
                            font.family: "monospace"
                            Layout.preferredWidth: 50
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        Text {
                            text: "End"
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.textDim
                        }

                        Slider {
                            id: trimEndSlider
                            Layout.fillWidth: true
                            from: 0
                            to: clipDuration
                            value: trimEnd
                            onValueChanged: {
                                if (trimEndSlider.pressed || trimEndSlider.activeFocus) {
                                    sbWindow.trimEnd = Math.max(value, sbWindow.trimStart + 0.05)
                                    PulseForge.setClipTrim(sbWindow.trimStart, sbWindow.trimEnd)
                                    clipEditorCanvas.requestPaint()
                                }
                            }
                            Behavior on value { NumberAnimation { duration: 50 } }
                        }

                        Text {
                            text: trimEnd.toFixed(2) + "s"
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.trimColor
                            font.family: "monospace"
                            Layout.preferredWidth: 50
                        }
                    }

                    // ─── Gain (clip level) ───
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        Text {
                            text: "Gain"
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.textDim
                        }

                        Slider {
                            id: gainSlider
                            Layout.fillWidth: true
                            from: 0.0
                            to: 2.0
                            stepSize: 0.01
                            value: sbWindow.clipGain
                            enabled: hasClip
                            onMoved: sbWindow.applyClipGain(value)
                            onValueChanged: {
                                // Reflect programmatic changes (Normalize / load)
                                if (!pressed && Math.abs(value - sbWindow.clipGain) > 0.001) {
                                    value = sbWindow.clipGain
                                }
                            }
                        }

                        Text {
                            text: Math.round(sbWindow.clipGain * 100) + "% · " + sbWindow.gainDbText(sbWindow.clipGain * 100)
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.textColor
                            font.family: "monospace"
                            Layout.preferredWidth: 108
                            horizontalAlignment: Text.AlignRight
                        }

                        // Red clip indicator — live as the slider moves
                        Rectangle {
                            width: 12
                            height: 12
                            radius: 2
                            Layout.alignment: Qt.AlignVCenter
                            color: sbWindow.clipClipping ? Theme.red : Theme.inset
                            border.width: 1
                            border.color: sbWindow.clipClipping ? Theme.dangerText : sbWindow.borderColor
                            visible: hasClip
                        }

                        Button {
                            text: "Normalize"
                            enabled: hasClip
                            height: 26
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(10)
                                font.bold: true
                                color: parent.enabled ? sbWindow.textColor : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: sbWindow.bgDark
                                border.color: sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 26
                                implicitWidth: 78
                            }
                            onClicked: {
                                var g = PulseForge.normalizeClip()
                                sbWindow.clipGain = g
                                gainSlider.value = g
                                var st = PulseForge.getClipClipState()
                                sbWindow.clipClipping = st.clipping === true
                                clipEditorCanvas.requestPaint()
                            }
                        }
                    }

                    // ─── Playback + Publish controls ───
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6

                        Button {
                            text: clipPlaying ? "⏹ Stop" : "▶ Play"
                            enabled: hasClip
                            height: 30
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(11)
                                font.bold: true
                                color: parent.enabled ? (clipPlaying ? sbWindow.recordRed : sbWindow.streamGreen) : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: sbWindow.bgDark
                                border.color: sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 30
                                implicitWidth: 80
                            }
                            onClicked: {
                                if (clipPlaying) {
                                    PulseForge.stopClipPreview()
                                    clipPlaying = false
                                } else {
                                    PulseForge.playClipPreview()
                                    clipPlaying = true
                                    playTimer.start()
                                }
                            }
                        }

                        Button {
                            text: "↩ Reset Trim"
                            enabled: hasClip
                            height: 30
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(11)
                                color: parent.enabled ? sbWindow.textColor : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: sbWindow.bgDark
                                border.color: sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 30
                                implicitWidth: 80
                            }
                            onClicked: {
                                sbWindow.trimStart = 0
                                sbWindow.trimEnd = clipDuration
                                PulseForge.setClipTrim(0, clipDuration)
                                clipEditorCanvas.requestPaint()
                            }
                        }

                        Item { Layout.fillWidth: true }

                        // ─── Clip name input + Publish ───
                        TextField {
                            id: clipNameInput
                            placeholderText: "Clip name (auto if empty)"
                            text: ""
                            font.pixelSize: Theme.sc(10)
                            color: sbWindow.textColor
                            Layout.preferredWidth: 140
                            height: 30
                            verticalAlignment: TextInput.AlignVCenter
                            background: Rectangle {
                                color: sbWindow.bgDark
                                border.color: clipNameInput.activeFocus ? sbWindow.publishGold : sbWindow.borderColor
                                border.width: 1
                                radius: 5
                            }

                            onAccepted: publishBtn.clicked()

                            Keys.onReturnPressed: publishBtn.clicked()
                        }

                        Button {
                            id: publishBtn
                            text: "★ Publish"
                            enabled: hasClip
                            height: 30
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(11)
                                font.bold: true
                                color: parent.enabled ? sbWindow.publishGold : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: Theme.goldSurface
                                border.color: parent.enabled ? sbWindow.publishGold : sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 30
                                implicitWidth: 70
                            }
                            onClicked: {
                                sbWindow.attemptPublish(clipNameInput.text)
                            }
                        }

                        // Overwrite the loaded source file in place (only when a
                        // file is loaded, not for a fresh channel capture)
                        Button {
                            id: overwriteBtn
                            text: "Overwrite"
                            visible: sbWindow.clipSource !== ""
                            enabled: hasClip
                            height: 30
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(11)
                                font.bold: true
                                color: parent.enabled ? Theme.dangerText : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: Theme.dangerSurface
                                border.color: parent.enabled ? Theme.dangerBorder : sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 30
                                implicitWidth: 80
                            }
                            onClicked: sbWindow.showOverwriteDialog = true
                        }

                        Button {
                            text: "Discard"
                            enabled: hasClip
                            height: 30
                            contentItem: Text {
                                text: parent.text
                                font.pixelSize: Theme.sc(11)
                                color: parent.enabled ? Theme.dangerText : sbWindow.textDim
                                anchors.fill: parent
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                            background: Rectangle {
                                color: sbWindow.bgDark
                                border.color: sbWindow.borderColor
                                border.width: 1
                                radius: 5
                                implicitHeight: 30
                                implicitWidth: 70
                            }
                            onClicked: {
                                PulseForge.clearClip()
                                hasClip = false
                                clipWaveform = []
                                editorMode = false
                                clipEditorCanvas.requestPaint()
                            }
                        }
                    }

                    // Hint text
                    Text {
                        text: "Drag orange handles to trim · Click waveform to play · Publish saves MP3 to ~/Music/Soundboard REC/"
                        font.pixelSize: Theme.sc(8)
                        color: sbWindow.textDim
                        Layout.alignment: Qt.AlignHCenter
                    }
                }
            }
        }
    }

    // ─── In-app name-collision dialog (no system popups) ───
    Rectangle {
        id: collisionOverlay
        anchors.fill: parent
        color: Theme.scrim
        visible: sbWindow.showCollisionDialog
        z: 1000

        MouseArea { anchors.fill: parent }  // block interaction with the window behind

        Rectangle {
            width: Math.min(420, collisionOverlay.width - 40)
            height: collisionColumn.implicitHeight + 36
            anchors.centerIn: parent
            radius: 10
            color: sbWindow.bgCard
            border.color: sbWindow.publishGold
            border.width: 1

            ColumnLayout {
                id: collisionColumn
                anchors.fill: parent
                anchors.margins: 18
                spacing: 10

                Text {
                    text: "★ Name already exists"
                    font.pixelSize: Theme.sc(14)
                    font.bold: true
                    color: sbWindow.publishGold
                    Layout.fillWidth: true
                }
                Text {
                    text: "\"" + sbWindow.collisionName + "\" already exists in the soundboard folder."
                    font.pixelSize: Theme.sc(11)
                    color: sbWindow.textColor
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                }
                Text {
                    text: "Save under a different name, or overwrite the existing file:"
                    font.pixelSize: Theme.sc(10)
                    color: sbWindow.textDim
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                }
                TextField {
                    id: collisionNameInput
                    text: sbWindow.collisionSuggestionStem
                    font.pixelSize: Theme.sc(11)
                    color: sbWindow.textColor
                    Layout.fillWidth: true
                    height: 30
                    verticalAlignment: TextInput.AlignVCenter
                    selectByMouse: true
                    background: Rectangle {
                        color: sbWindow.bgDark
                        border.color: collisionNameInput.activeFocus ? sbWindow.publishGold : sbWindow.borderColor
                        border.width: 1
                        radius: 5
                    }
                    Keys.onReturnPressed: collisionSaveBtn.clicked()
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Item { Layout.fillWidth: true }
                    Button {
                        text: "Cancel"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            color: sbWindow.textColor
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: sbWindow.bgDark
                            border.color: sbWindow.borderColor
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 70
                        }
                        onClicked: sbWindow.showCollisionDialog = false
                    }
                    Button {
                        text: "Overwrite"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            color: Theme.dangerText
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: Theme.dangerSurface
                            border.color: Theme.dangerBorder
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 80
                        }
                        onClicked: sbWindow.resolveCollision(true)
                    }
                    Button {
                        id: collisionSaveBtn
                        text: "Save as new"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            font.bold: true
                            color: sbWindow.publishGold
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: Theme.goldSurface
                            border.color: sbWindow.publishGold
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 90
                        }
                        onClicked: sbWindow.resolveCollision(false)
                    }
                }
            }
        }
    }

    // ─── In-app tab-delete confirmation (no system popups) ───
    Rectangle {
        id: deleteTabOverlay
        anchors.fill: parent
        color: Theme.scrim
        visible: sbWindow.showDeleteDialog
        z: 1000

        MouseArea { anchors.fill: parent }  // block interaction with the window behind

        Rectangle {
            width: Math.min(420, deleteTabOverlay.width - 40)
            height: deleteTabColumn.implicitHeight + 36
            anchors.centerIn: parent
            radius: 10
            color: sbWindow.bgCard
            border.color: sbWindow.recordRed
            border.width: 1

            ColumnLayout {
                id: deleteTabColumn
                anchors.fill: parent
                anchors.margins: 18
                spacing: 10

                Text {
                    text: "✕ Delete tab?"
                    font.pixelSize: Theme.sc(14)
                    font.bold: true
                    color: sbWindow.recordRed
                    Layout.fillWidth: true
                }
                Text {
                    text: "\"" + sbWindow.pendingDeleteLabel + "\" has sounds assigned to it."
                    font.pixelSize: Theme.sc(11)
                    color: sbWindow.textColor
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                }
                Text {
                    text: "Deleting the tab unbinds its slots. The sound files on disk are kept."
                    font.pixelSize: Theme.sc(10)
                    color: sbWindow.textDim
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                }

                CheckBox {
                    id: deleteDontAskChk
                    text: "Don't ask again"
                    font.pixelSize: Theme.sc(10)
                    Layout.fillWidth: true
                    indicator: Rectangle {
                        implicitWidth: 14
                        implicitHeight: 14
                        x: deleteDontAskChk.leftPadding
                        y: deleteDontAskChk.topPadding + deleteDontAskChk.availableHeight / 2 - height / 2
                        radius: 3
                        color: deleteDontAskChk.checked ? sbWindow.accent : sbWindow.bgDark
                        border.width: 1
                        border.color: deleteDontAskChk.checked ? sbWindow.accent : sbWindow.borderColor
                        Text {
                            anchors.centerIn: parent
                            text: "✓"
                            font.pixelSize: Theme.sc(9)
                            font.bold: true
                            color: "white"
                            visible: deleteDontAskChk.checked
                        }
                    }
                    contentItem: Text {
                        text: deleteDontAskChk.text
                        font.pixelSize: Theme.sc(10)
                        color: sbWindow.textDim
                        leftPadding: deleteDontAskChk.indicator.width + 6
                        verticalAlignment: Text.AlignVCenter
                    }
                    onToggled: {
                        if (typeof PulseForge !== "undefined")
                            PulseForge.setSoundboardDeleteConfirmDisabled(checked)
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Item { Layout.fillWidth: true }
                    Button {
                        text: "Cancel"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            color: sbWindow.textColor
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: sbWindow.bgDark
                            border.color: sbWindow.borderColor
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 70
                        }
                        onClicked: {
                            sbWindow.showDeleteDialog = false
                            sbWindow.pendingDeleteIndex = -1
                        }
                    }
                    Button {
                        id: deleteTabConfirmBtn
                        text: "Delete"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            font.bold: true
                            color: Theme.dangerText
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: Theme.dangerSurface
                            border.color: Theme.dangerBorder
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 80
                        }
                        onClicked: sbWindow.confirmDeleteTab()
                    }
                }
            }
        }
    }

    // ─── In-app overwrite-confirm dialog (no system popups) ───
    Rectangle {
        id: overwriteOverlay
        anchors.fill: parent
        color: Theme.scrim
        visible: sbWindow.showOverwriteDialog
        z: 1001

        MouseArea { anchors.fill: parent }  // block interaction with the window behind

        Rectangle {
            width: Math.min(420, overwriteOverlay.width - 40)
            height: overwriteColumn.implicitHeight + 36
            anchors.centerIn: parent
            radius: 10
            color: sbWindow.bgCard
            border.color: Theme.dangerBorder
            border.width: 1

            ColumnLayout {
                id: overwriteColumn
                anchors.fill: parent
                anchors.margins: 18
                spacing: 10

                Text {
                    text: "✎ Overwrite file?"
                    font.pixelSize: Theme.sc(14)
                    font.bold: true
                    color: Theme.dangerText
                    Layout.fillWidth: true
                }
                Text {
                    text: "This will replace \"" + sbWindow._basename(sbWindow.clipSource) + "\" on disk with the trimmed clip."
                    font.pixelSize: Theme.sc(11)
                    color: sbWindow.textColor
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                }
                Text {
                    text: "Every soundboard slot using this file will change. This cannot be undone."
                    font.pixelSize: Theme.sc(10)
                    color: sbWindow.textDim
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Item { Layout.fillWidth: true }
                    Button {
                        text: "Cancel"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            color: sbWindow.textColor
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: sbWindow.bgDark
                            border.color: sbWindow.borderColor
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 70
                        }
                        onClicked: sbWindow.showOverwriteDialog = false
                    }
                    Button {
                        id: overwriteConfirmBtn
                        text: "Overwrite"
                        height: 30
                        contentItem: Text {
                            text: parent.text
                            font.pixelSize: Theme.sc(11)
                            font.bold: true
                            color: Theme.dangerText
                            anchors.fill: parent
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                        background: Rectangle {
                            color: Theme.dangerSurface
                            border.color: Theme.dangerBorder
                            border.width: 1
                            radius: 5
                            implicitHeight: 30
                            implicitWidth: 90
                        }
                        onClicked: sbWindow.doOverwrite()
                    }
                }
            }
        }
    }
}
