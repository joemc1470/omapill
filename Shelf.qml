import QtQuick
import QtQuick.Controls as C
import QtQuick.Shapes as Shapes
import qs.Commons
import qs.Commons as Commons

// The expanded shelf: free-placement half-column grid + Mode pills + Settings popover + widget tray.
Item {
    id: root
    property var service: null
    property double now: 0
    property bool pinned: false
    property int maxWidth: 1000
    property int maxHeight: 900
    readonly property var snapshot: service ? service.snapshot : ({})
    signal closeRequested()
    signal interacted()
    signal pinToggled()
    signal prompterRequested()
    signal quickAddRequested(string day)

    property bool settingsOpen: false
    readonly property bool plexampOn: snapshot.settings?.plexamp === true
    readonly property bool homelabOn: snapshot.settings?.homelab === true || snapshot.settings?.obs === true || snapshot.homelab?.enabled === true
    readonly property string activeMode: snapshot.mode?.active || "coding"

    // Plexamp is merged into Now Playing; Homelab & Studio is opt-in.
    readonly property var allCards: [
        {id: "files", label: "File Tray", icon: "folder", color: "#0a84ff"},
        {id: "nowplaying", label: "Now Playing", icon: "music_note", color: "#ff375f"},
        {id: "focus", label: "Focus", icon: "timer", color: "#ff9f0a"},
        {id: "meetings", label: "Calendar", icon: "event", color: "#ff453a"},
        {id: "clipboard", label: "Clipboard", icon: "content_paste", color: "#64d2ff"},
        {id: "agents", label: "Agents", icon: "smart_toy", color: "#bf5af2"},
        {id: "teleprompter", label: "Teleprompter", icon: "subtitles", color: "#30d158"},
        {id: "homelab", label: "Studio", icon: "precision_manufacturing", color: "#ff9f0a"},
        {id: "controls", label: "Controls", icon: "tune", color: "#8e8e93"}
    ]
    readonly property var catalog: allCards.filter(c => c.id !== "homelab" || homelabOn)
    readonly property var widths: ({approvals: 1, nowplaying: 1, plexamp: 1, focus: 1, files: 1, meetings: 1, clipboard: 1, agents: 1, teleprompter: 1, homelab: 1, controls: 1})

    // Grid units: Small (1x1), Medium (2x1), Large (2x2), Wide (4x1).
    readonly property var sizeUnits: ({s: {w: 1, h: 1}, m: {w: 2, h: 1}, l: {w: 2, h: 2}, w: {w: 4, h: 1}})
    readonly property var allowedSizes: ({
        files: ["s", "m"], nowplaying: ["s", "m", "w"], plexamp: ["m"], focus: ["s", "m"],
        meetings: ["l"], clipboard: ["m", "w"], agents: ["m"], teleprompter: ["m"],
        homelab: ["m", "w"], controls: ["s", "m"]
    })
    readonly property var defaultSize: ({
        files: "m", nowplaying: "m", plexamp: "m", focus: "m", meetings: "l",
        clipboard: "m", agents: "m", teleprompter: "m", homelab: "m", controls: "s"
    })
    function sizeLabel(s) { return ({s: "S", m: "M", l: "L", w: "W"})[s] || "M"; }
    function sizeOf(id) {
        const saved = layout[id];
        const picked = Array.isArray(saved) && saved.length === 3 ? saved[2] : null;
        const allowed = allowedSizes[id] || ["m"];
        return (picked && allowed.indexOf(picked) >= 0) ? picked : (defaultSize[id] || "m");
    }
    function unitsOf(id) { return sizeUnits[sizeOf(id)] || sizeUnits.m; }
    function span(id) { return unitsOf(id).h; }
    function cardH(id) { const h = span(id); return h * cardHeight + (h - 1) * gap; }

    readonly property var defaults: ["nowplaying", "focus"]
    // Gracefully migrate legacy "plexamp" card IDs to merged "nowplaying" without duplicates.
    readonly property var selected: {
        const saved = snapshot.settings?.shelfCards;
        if (!Array.isArray(saved)) return defaults;
        const out = [];
        for (let i = 0; i < saved.length; i++) {
            const mapped = saved[i] === "plexamp" ? "nowplaying" : saved[i];
            if (widths[mapped] !== undefined && out.indexOf(mapped) < 0) {
                if (mapped !== "homelab" || homelabOn) out.push(mapped);
            }
        }
        return out;
    }
    property string extra: ""
    property bool editing: false
    readonly property int approvalsCount: (snapshot.approvals || []).length
    readonly property var cards: (approvalsCount ? ["approvals"] : []).concat(selected).concat(extra && selected.indexOf(extra) < 0 ? [extra] : [])

    readonly property int pad: 16
    readonly property int gap: 10
    readonly property int headerHeight: 40
    readonly property int cardHeight: 184
    readonly property int trayHeight: 86
    readonly property int colWidth: 360
    readonly property int unitWidth: (colWidth - gap) / 2
    readonly property int maxFullCols: Math.max(1, Math.min(3, Math.floor((maxWidth - 2 * pad + gap) / (colWidth + gap))))
    readonly property int unitCols: maxFullCols * 2
    readonly property int cols: editing ? unitCols : Math.max(1, Math.min(unitCols, cards.reduce((a, id) => a + Math.min(unitsOf(id).w, unitCols), 0)))

    // Saved free-placement slots: {cardId: [col, row]} or {cardId: [col, row, size]}.
    readonly property var layout: {
        const saved = snapshot.settings?.shelfLayout;
        if (!saved || typeof saved !== "object" || Array.isArray(saved)) return ({});
        if (saved.plexamp && !saved.nowplaying) {
            const migrated = Object.assign({}, saved);
            migrated.nowplaying = saved.plexamp;
            return migrated;
        }
        return saved;
    }

    // Grid placement with clamped effective width Math.min(u.w, cols) and hard GRID_MAX_ROWS = 20
    // aligned strictly with omapill/bridge.py so QML never proposes or saves out-of-range rows.
    readonly property int maxRows: 20
    readonly property var placed: {
        const GRID_MAX_ROWS = 20;
        const used = [];
        const free = (r, c, w, h) => {
            if (c < 0 || r < 0 || c + w > cols || r + h > GRID_MAX_ROWS) return false;
            for (let dr = 0; dr < h; dr++) for (let dc = 0; dc < w; dc++) if (used[r + dr] && used[r + dr][c + dc]) return false;
            return true;
        };
        const mark = (r, c, w, h) => {
            for (let dr = 0; dr < h; dr++) {
                used[r + dr] = used[r + dr] || [];
                for (let dc = 0; dc < w; dc++) used[r + dr][c + dc] = true;
            }
        };
        const slots = {};
        const fallback = [];
        let rowsUsed = 0;
        for (const id of cards) {
            const u = unitsOf(id);
            const effW = Math.max(1, Math.min(u.w, cols));
            const saved = id !== "approvals" ? layout[id] : undefined;
            if (Array.isArray(saved) && saved.length >= 2 && Number.isInteger(saved[0]) && Number.isInteger(saved[1]) && saved[1] + u.h <= GRID_MAX_ROWS && free(saved[1], saved[0], effW, u.h)) {
                mark(saved[1], saved[0], effW, u.h);
                slots[id] = {row: saved[1], col: saved[0], w: effW, h: u.h};
                rowsUsed = Math.max(rowsUsed, saved[1] + u.h);
            } else fallback.push(id);
        }
        for (const id of fallback) {
            const u = unitsOf(id);
            const effW = Math.max(1, Math.min(u.w, cols));
            let r = 0, c = 0, found = false;
            while (!found && r + u.h <= GRID_MAX_ROWS) {
                for (c = 0; c <= cols - effW && !found; c++) if (free(r, c, effW, u.h)) found = true;
                if (!found) { r++; c = 0; } else c--;
            }
            if (!found) { r = Math.max(0, GRID_MAX_ROWS - u.h); c = 0; }
            mark(r, c, effW, u.h);
            slots[id] = {row: r, col: c, w: effW, h: u.h};
            rowsUsed = Math.max(rowsUsed, r + u.h);
        }
        const out = cards.map(id => {
            const s = slots[id];
            return {id: id, row: s.row, col: s.col, w: s.w, h: s.h,
                    x: s.col * (unitWidth + gap), y: s.row * (cardHeight + gap),
                    pw: s.w * unitWidth + (s.w - 1) * gap, ph: s.h * cardHeight + (s.h - 1) * gap};
        });
        return {cards: out, rows: rowsUsed};
    }

    function slotOf(id) { const p = placed.cards.find(c => c.id === id); return p ? {col: p.col, row: p.row, w: p.w, h: p.h} : null; }

    function fitsAt(id, col, row) {
        const GRID_MAX_ROWS = 20;
        const u = unitsOf(id);
        const effW = Math.max(1, Math.min(u.w, cols));
        if (!Number.isInteger(col) || !Number.isInteger(row) || col < 0 || row < 0 || col + effW > cols || row + u.h > GRID_MAX_ROWS) {
            return {ok: false, swapWith: null, targetCol: col, targetRow: row};
        }
        const occupants = new Set();
        for (const p of placed.cards) {
            if (p.id === id) continue;
            for (let dr = 0; dr < p.h; dr++) for (let dc = 0; dc < p.w; dc++)
                for (let er = 0; er < u.h; er++) for (let ec = 0; ec < effW; ec++)
                    if (p.col + dc === col + ec && p.row + dr === row + er) occupants.add(p.id);
        }
        if (occupants.size === 0) return {ok: true, swapWith: null, targetCol: col, targetRow: row};
        if (occupants.size === 1) {
            const otherId = [...occupants][0];
            const other = slotOf(otherId);
            const current = slotOf(id);
            if (other && current && other.w === effW && other.h === u.h && other.col + effW <= cols && other.row + u.h <= GRID_MAX_ROWS && current.col + other.w <= cols && current.row + other.h <= GRID_MAX_ROWS) {
                const used = new Set();
                for (const p of placed.cards) {
                    let pc = p.col, pr = p.row, pw = p.w, ph = p.h;
                    if (p.id === id) { pc = other.col; pr = other.row; pw = effW; ph = u.h; }
                    else if (p.id === otherId) { pc = current.col; pr = current.row; }
                    if (pc < 0 || pr < 0 || pc + pw > cols || pr + ph > GRID_MAX_ROWS) return {ok: false, swapWith: null, targetCol: col, targetRow: row};
                    for (let dr = 0; dr < ph; dr++) for (let dc = 0; dc < pw; dc++) {
                        const cell = (pc + dc) + "," + (pr + dr);
                        if (used.has(cell)) return {ok: false, swapWith: null, targetCol: col, targetRow: row};
                        used.add(cell);
                    }
                }
                return {ok: true, swapWith: otherId, targetCol: other.col, targetRow: other.row};
            }
        }
        return {ok: false, swapWith: null, targetCol: col, targetRow: row};
    }

    function saveLayout(next) {
        const GRID_MAX_ROWS = 20;
        const _units = (typeof sizeUnits !== "undefined") ? sizeUnits : {s:{w:1,h:1}, m:{w:2,h:1}, l:{w:2,h:2}, w:{w:4,h:1}};
        const _defs = (typeof defaultSize !== "undefined") ? defaultSize : {};
        const _cols = (typeof cols !== "undefined") ? cols : 6;
        const keep = {};
        const occupied = new Set();
        for (const id of selected) {
            const slot = next[id];
            if (!Array.isArray(slot) || (slot.length !== 2 && slot.length !== 3)) continue;
            const c = slot[0], r = slot[1];
            const sz = slot.length === 3 ? slot[2] : (_defs[id] || "m");
            const u = _units[sz];
            if (!u || !Number.isInteger(c) || !Number.isInteger(r)) return;
            if (c < 0 || r < 0 || c + u.w > _cols || r + u.h > GRID_MAX_ROWS) return;
            for (let dr = 0; dr < u.h; dr++) for (let dc = 0; dc < u.w; dc++) {
                const cell = (c + dc) + "," + (r + dr);
                if (occupied.has(cell)) return;
                occupied.add(cell);
            }
            keep[id] = slot;
        }
        setting("shelfLayout", keep);
    }

    function dropCard(id, col, row) {
        const GRID_MAX_ROWS = 20;
        const u = unitsOf(id);
        if (!Number.isInteger(col) || !Number.isInteger(row) || row < 0 || row + u.h > GRID_MAX_ROWS) return;
        const fit = fitsAt(id, col, row);
        if (!fit.ok) return;
        const current = slotOf(id);
        const destCol = fit.targetCol !== undefined ? fit.targetCol : col;
        const destRow = fit.targetRow !== undefined ? fit.targetRow : row;
        if (destRow + u.h > GRID_MAX_ROWS) return;
        const next = Object.assign({}, layout);
        next[id] = [destCol, destRow, sizeOf(id)];
        if (fit.swapWith && current) next[fit.swapWith] = [current.col, current.row, sizeOf(fit.swapWith)];
        saveLayout(next);
    }

    // Accessible reorder: shifts into a free cell OR swaps cleanly with an adjacent same-size neighbor.
    function canMove(id, dcol, drow) {
        const spot = slotOf(id);
        if (!spot) return false;
        const fit = fitsAt(id, spot.col + dcol, spot.row + drow);
        return fit.ok;
    }

    function moveTo(id, dcol, drow) {
        if (!canMove(id, dcol, drow)) return;
        const spot = slotOf(id);
        const fit = fitsAt(id, spot.col + dcol, spot.row + drow);
        const destCol = fit.targetCol !== undefined ? fit.targetCol : (spot.col + dcol);
        const destRow = fit.targetRow !== undefined ? fit.targetRow : (spot.row + drow);
        const next = Object.assign({}, layout);
        next[id] = [destCol, destRow, sizeOf(id)];
        if (fit.swapWith) next[fit.swapWith] = [spot.col, spot.row, sizeOf(fit.swapWith)];
        saveLayout(next);
    }

    function canResize(id, size) {
        const GRID_MAX_ROWS = 20;
        const spot = slotOf(id);
        if (!spot) return false;
        const u = sizeUnits[size];
        if (!u) return false;
        if (spot.col + u.w > cols || spot.row + u.h > GRID_MAX_ROWS) return false;
        for (const p of placed.cards) {
            if (p.id === id) continue;
            for (let dr = 0; dr < p.h; dr++) for (let dc = 0; dc < p.w; dc++)
                for (let er = 0; er < u.h; er++) for (let ec = 0; ec < u.w; ec++)
                    if (p.col + dc === spot.col + ec && p.row + dr === spot.row + er) return false;
        }
        return true;
    }

    function resizeCard(id, size) {
        if (!canResize(id, size)) return;
        const spot = slotOf(id);
        const next = Object.assign({}, layout);
        next[id] = [spot.col, spot.row, size];
        saveLayout(next);
    }

    property string dragId: ""
    property var dragHover: null
    readonly property var dragFit: (dragId && dragHover) ? fitsAt(dragId, dragHover.col, dragHover.row) : null
    readonly property int editRows: Math.min(root.maxRows, Math.max(placed.rows, 1) + 1)
    readonly property var occupiedCells: {
        const s = new Set();
        for (const p of placed.cards) for (let dr = 0; dr < p.h; dr++) for (let dc = 0; dc < p.w; dc++) s.add((p.col + dc) + "," + (p.row + dr));
        return s;
    }
    readonly property var emptyCells: {
        const out = [];
        for (let r = 0; r < editRows; r++) for (let c = 0; c < cols; c++) if (!occupiedCells.has(c + "," + r)) out.push({col: c, row: r});
        return out;
    }

    readonly property int cardsWidth: cols * unitWidth + (cols - 1) * gap
    readonly property int cardsHeight: placed.rows ? placed.rows * cardHeight + (placed.rows - 1) * gap : cardHeight
    readonly property int editGridHeight: editRows * cardHeight + (editRows - 1) * gap
    readonly property int trayWidth: catalog.length * 72 + (catalog.length - 1) * 6 + 68
    readonly property int chromeHeight: headerHeight + pad + (editing ? trayHeight : 0)
    readonly property int visibleCardsHeight: Math.max(Math.min(cardsHeight, cardHeight), Math.min(cardsHeight, 2 * cardHeight + gap, maxHeight - chromeHeight))
    readonly property int preferredWidth: Math.min(maxWidth, pad * 2 + Math.max(cards.length ? cardsWidth : 320, editing ? trayWidth : 0, 560))
    readonly property int preferredHeight: Math.max(
        chromeHeight + visibleCardsHeight,
        settingsOpen ? Math.min(maxHeight, headerHeight + 372) : 0
    )

    function act(op, data) { interacted(); if (service) service.command(op, data || {}); }
    function setting(key, value) { interacted(); if (service) service.setting(key, value); }
    function reveal(card) {
        const mapped = card === "plexamp" ? "nowplaying" : card;
        if (!mapped) return;
        extra = mapped;
        Qt.callLater(() => {
            const spot = placed.cards.find(p => p.id === mapped);
            const top = spot ? spot.y : 0;
            strip.contentY = Math.max(0, Math.min(top, Math.max(0, strip.contentHeight - strip.height)));
        });
    }
    function reset() { extra = ""; editing = false; settingsOpen = false; }
    function toggleCard(id) {
        const next = selected.indexOf(id) >= 0 ? selected.filter(x => x !== id) : selected.concat([id]);
        if (extra === id) extra = "";
        setting("shelfCards", next);
    }

    // Layered Escape unwinding: Settings popover -> inner card picker -> edit mode -> close shelf.
    function handleEscape() {
        if (settingsOpen) { settingsOpen = false; return true; }
        for (let i = 0; i < cardRepeater.count; i++) {
            const loader = cardRepeater.itemAt(i);
            if (loader && loader.item && typeof loader.item.closeInner === "function" && loader.item.closeInner()) {
                return true;
            }
        }
        if (editing) { editing = false; return true; }
        return false;
    }

    function focusCardAt(idx) {
        if (idx < 0 || idx >= cardRepeater.count) return false;
        const loader = cardRepeater.itemAt(idx);
        if (!loader || !loader.item) return false;
        const top = loader.y;
        strip.contentY = Math.max(0, Math.min(top, Math.max(0, strip.contentHeight - strip.height)));
        loader.item.forceActiveFocus();
        interacted();
        return true;
    }

    function focusClipboardSearch() {
        if (cards.indexOf("clipboard") < 0) reveal("clipboard");
        Qt.callLater(() => {
            for (let i = 0; i < cardRepeater.count; i++) {
                const loader = cardRepeater.itemAt(i);
                if (loader && loader.cardId === "clipboard" && loader.item && typeof loader.item.focusSearch === "function") {
                    loader.item.focusSearch();
                    break;
                }
            }
        });
        interacted();
        return true;
    }

    // Shelf keyboard shortcuts: 1-9 focus cards, / clipboard search, E edit mode.
    function handleKey(event) {
        if (event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) return false;
        if (event.key === Qt.Key_Slash) return focusClipboardSearch();
        if (event.key === Qt.Key_E) { editing = !editing; interacted(); return true; }
        if (event.key >= Qt.Key_1 && event.key <= Qt.Key_9) {
            return focusCardAt(event.key - Qt.Key_1);
        }
        return false;
    }

    // Header: status | Mode pills | Done / Settings / Edit / Pin / Close
    Item {
        id: header
        x: root.pad + 4; width: root.width - 2 * root.pad - 8
        height: root.headerHeight
        Row {
            id: statusRow
            anchors.verticalCenter: parent.verticalCenter
            spacing: 7
            Rectangle {
                width: 7; height: 7; radius: 3.5; anchors.verticalCenter: parent.verticalCenter
                color: root.approvalsCount ? "#ff453a" : (root.snapshot.connected ? "#30d158" : Commons.Color.muted)
            }
            IslandText {
                text: root.approvalsCount ? "Needs you" : (root.snapshot.connected ? "OmaPill" : "Connecting…")
                font.pixelSize: 12; font.weight: Font.DemiBold
                color: root.approvalsCount ? "#ff6961" : "#d1d1d6"
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        // Mode switcher pills (hidden when error text is showing or space is ultra tight)
        Row {
            id: modePills
            anchors.centerIn: parent
            spacing: 4
            visible: !(root.service?.error) && header.width >= 480
            Repeater {
                model: [
                    {id: "coding", label: "Coding", tint: "#bf5af2"},
                    {id: "streaming", label: "Stream", tint: "#ff453a"},
                    {id: "meeting", label: "Meet", tint: "#30d158"},
                    {id: "focus", label: "Focus", tint: "#ff9f0a"}
                ]
                Rectangle {
                    id: modePill
                    required property var modelData
                    readonly property bool on: root.activeMode === modelData.id
                    readonly property color tintColor: Qt.color(modelData.tint)
                    width: mpLabel.implicitWidth + 16; height: 22; radius: 11
                    color: on ? Qt.rgba(tintColor.r, tintColor.g, tintColor.b, 0.22) : (mpMouse.containsMouse ? "#242426" : "#18181a")
                    border.width: on || modePill.activeFocus ? 1 : 0
                    border.color: on ? modelData.tint : Commons.Color.accent
                    activeFocusOnTab: true
                    Accessible.role: Accessible.Button
                    Accessible.name: "Mode " + modelData.label
                    Keys.onReturnPressed: root.act("mode.set", {mode: modelData.id})
                    Keys.onSpacePressed: root.act("mode.set", {mode: modelData.id})
                    IslandText {
                        id: mpLabel
                        anchors.centerIn: parent
                        text: modePill.modelData.label
                        font.pixelSize: 10; font.weight: modePill.on ? Font.DemiBold : Font.Medium
                        color: modePill.on ? modePill.modelData.tint : Commons.Color.muted
                    }
                    MouseArea {
                        id: mpMouse
                        anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                        onClicked: root.act("mode.set", {mode: modePill.modelData.id})
                    }
                }
            }
        }

        IslandText {
            anchors.centerIn: parent
            width: Math.min(implicitWidth, parent.width - 280)
            visible: text !== ""
            text: root.service?.error || ""
            color: "#ff6961"; font.pixelSize: 10
        }

        Row {
            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
            spacing: 4
            PillButton {
                visible: root.editing
                text: "Done"; primary: true
                anchors.verticalCenter: parent.verticalCenter
                onClicked: { root.editing = false; root.interacted(); }
            }
            IconButton {
                icon: "settings"; size: 26; iconSize: 16; tint: Commons.Color.muted
                active: root.settingsOpen; activeTint: Commons.Color.accent
                Accessible.name: "OmaPill settings"
                onClicked: { root.settingsOpen = !root.settingsOpen; root.interacted(); }
            }
            IconButton {
                icon: "widgets"; size: 26; iconSize: 16; tint: Commons.Color.muted
                active: root.editing; activeTint: "#f5f5f7"
                Accessible.name: "Edit widgets (E)"
                onClicked: { root.editing = !root.editing; root.interacted(); }
            }
            IconButton {
                icon: "push_pin"; size: 26; iconSize: 15; tint: Commons.Color.muted
                active: root.pinned; activeTint: "#ff9f0a"; filled: root.pinned
                Accessible.name: root.pinned ? "Unpin" : "Pin open"
                onClicked: root.pinToggled()
            }
            IconButton {
                icon: "close"; size: 26; iconSize: 16; tint: Commons.Color.muted
                Accessible.name: "Close OmaPill"
                onClicked: root.closeRequested()
            }
        }
    }

    // Cards grid
    Flickable {
        id: strip
        x: root.pad; y: root.headerHeight
        width: root.width - 2 * root.pad; height: root.visibleCardsHeight
        contentWidth: width; contentHeight: grid.height
        flickableDirection: Flickable.VerticalFlick
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        clip: true
        C.ScrollBar.vertical: C.ScrollBar { policy: strip.interactive ? C.ScrollBar.AsNeeded : C.ScrollBar.AlwaysOff; width: 5 }

        Item {
            id: grid
            width: root.cardsWidth; height: root.editing ? root.editGridHeight : root.cardsHeight
            x: Math.max(0, Math.round((strip.width - width) / 2))

            Repeater {
                model: root.editing ? root.emptyCells : []
                Shapes.Shape {
                    id: cellOutline
                    required property var modelData
                    x: modelData.col * (root.unitWidth + root.gap); y: modelData.row * (root.cardHeight + root.gap)
                    width: root.unitWidth; height: root.cardHeight
                    z: -1
                    antialiasing: true
                    Shapes.ShapePath {
                        strokeColor: "#3a3a3c"; strokeWidth: 1.5; fillColor: "transparent"
                        strokeStyle: Shapes.ShapePath.DashLine; dashPattern: [3, 3]
                        startX: 1; startY: 1
                        PathLine { x: cellOutline.width - 1; y: 1 }
                        PathLine { x: cellOutline.width - 1; y: cellOutline.height - 1 }
                        PathLine { x: 1; y: cellOutline.height - 1 }
                        PathLine { x: 1; y: 1 }
                    }
                }
            }

            Repeater {
                id: cardRepeater
                model: root.placed.cards
                Loader {
                    id: cardLoader
                    required property var modelData
                    readonly property string cardId: modelData.id
                    property string wantedSize: {
                        const s = root.sizeOf(cardId);
                        return (s === "w" && root.cols < 4) ? "m" : s;
                    }
                    // Gate instantiation on shelf visibility so collapsed startup builds zero cards.
                    active: root.visible
                    x: modelData.x + (root.dragId === cardId ? dragArea.offsetX : 0)
                    y: modelData.y + (root.dragId === cardId ? dragArea.offsetY : 0)
                    width: modelData.pw; height: modelData.ph
                    opacity: root.dragId === cardId ? 0.35 : 1
                    Behavior on x { enabled: root.dragId !== cardId; NumberAnimation { duration: Style.duration(220); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    Behavior on y { enabled: root.dragId !== cardId; NumberAnimation { duration: Style.duration(220); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: ({
                        approvals: approvalsCard,
                        nowplaying: nowCard,
                        plexamp: nowCard,
                        focus: focusCard,
                        files: filesCard,
                        meetings: meetingsCard,
                        clipboard: clipCard,
                        agents: agentsCard,
                        teleprompter: prompterCard,
                        homelab: homelabCard,
                        controls: controlsCard
                    })[cardId] || null
                    onLoaded: if (item && "cardSize" in item) item.cardSize = wantedSize
                    onWantedSizeChanged: if (item && "cardSize" in item) item.cardSize = wantedSize

                    MouseArea {
                        id: dragArea
                        anchors.fill: parent
                        z: 5
                        enabled: root.editing && parent.cardId !== "approvals"
                        preventStealing: true
                        property real offsetX: 0
                        property real offsetY: 0
                        property real pressX: 0
                        property real pressY: 0
                        onPressed: mouse => { const p = mapToItem(grid, mouse.x, mouse.y); pressX = p.x; pressY = p.y; root.dragId = parent.cardId; }
                        onPositionChanged: mouse => {
                            if (root.dragId !== parent.cardId) return;
                            const p = mapToItem(grid, mouse.x, mouse.y);
                            offsetX = p.x - pressX; offsetY = p.y - pressY;
                            const rawCol = Math.round((parent.modelData.x + offsetX) / (root.unitWidth + root.gap));
                            const rawRow = Math.round((parent.modelData.y + offsetY) / (root.cardHeight + root.gap));
                            const maxCol = Math.max(0, root.cols - parent.modelData.w);
                            const maxRow = Math.max(0, root.editRows - parent.modelData.h);
                            root.dragHover = {col: Math.max(0, Math.min(maxCol, rawCol)), row: Math.max(0, Math.min(maxRow, rawRow))};
                        }
                        onReleased: {
                            if (root.dragHover) root.dropCard(parent.cardId, root.dragHover.col, root.dragHover.row);
                            root.dragId = ""; root.dragHover = null; offsetX = 0; offsetY = 0;
                        }
                    }

                    TapHandler {
                        enabled: !root.editing
                        longPressThreshold: 0.45
                        gesturePolicy: TapHandler.DragThreshold
                        onLongPressed: { root.editing = true; root.interacted(); }
                    }

                    // Edit toolbar anchored cleanly at bottom-center so card headers remain unobstructed.
                    Rectangle {
                        readonly property int pos: root.selected.indexOf(parent.cardId)
                        readonly property var sizes: root.allowedSizes[parent.cardId] || ["m"]
                        visible: root.editing && pos >= 0
                        z: 10
                        anchors.bottom: parent.bottom; anchors.horizontalCenter: parent.horizontalCenter; anchors.bottomMargin: 8
                        width: Math.max(moveRow.implicitWidth, sizeRow.implicitWidth) + 12
                        height: (sizes.length > 1 ? sizeRow.height + 4 : 0) + moveRow.height + 8
                        radius: 14
                        color: "#e6000000"; border.color: "#3a3a3c"
                        Column {
                            anchors.centerIn: parent
                            spacing: 2
                            Row {
                                id: sizeRow
                                visible: parent.parent.sizes.length > 1
                                anchors.horizontalCenter: parent.horizontalCenter
                                spacing: 3
                                Repeater {
                                    model: parent.parent.parent.sizes
                                    Rectangle {
                                        required property var modelData
                                        readonly property string cardId: cardLoader.cardId
                                        readonly property bool on: root.sizeOf(cardId) === modelData
                                        readonly property bool fits: on || root.canResize(cardId, modelData)
                                        width: 20; height: 18; radius: 5
                                        color: on ? "#0a84ff" : (fits ? "#2c2c2e" : "#3a1414")
                                        IslandText {
                                            anchors.centerIn: parent; text: root.sizeLabel(parent.modelData)
                                            font.pixelSize: 9; font.weight: Font.DemiBold
                                            color: parent.on ? "#ffffff" : (parent.fits ? "#d1d1d6" : "#6b4040")
                                        }
                                        MouseArea {
                                            anchors.fill: parent; enabled: parent.fits && !parent.on; cursorShape: Qt.PointingHandCursor
                                            onClicked: root.resizeCard(parent.cardId, parent.modelData)
                                        }
                                    }
                                }
                            }
                            Row {
                                id: moveRow
                                anchors.horizontalCenter: parent.horizontalCenter
                                spacing: 4
                                IconButton { icon: "chevron_left"; size: 26; iconSize: 16; tint: root.canMove(cardLoader.cardId, -1, 0) ? "#f5f5f7" : "#48484a"; Accessible.name: "Move widget left"
                                             onClicked: root.moveTo(cardLoader.cardId, -1, 0) }
                                IconButton { icon: "keyboard_arrow_up"; size: 26; iconSize: 16; tint: root.canMove(cardLoader.cardId, 0, -1) ? "#f5f5f7" : "#48484a"; Accessible.name: "Move widget up"
                                             onClicked: root.moveTo(cardLoader.cardId, 0, -1) }
                                IconButton { icon: "keyboard_arrow_down"; size: 26; iconSize: 16; tint: root.canMove(cardLoader.cardId, 0, 1) ? "#f5f5f7" : "#48484a"; Accessible.name: "Move widget down"
                                             onClicked: root.moveTo(cardLoader.cardId, 0, 1) }
                                IconButton { icon: "chevron_right"; size: 26; iconSize: 16; tint: root.canMove(cardLoader.cardId, 1, 0) ? "#f5f5f7" : "#48484a"; Accessible.name: "Move widget right"
                                             onClicked: root.moveTo(cardLoader.cardId, 1, 0) }
                            }
                        }
                    }
                }
            }

            Rectangle {
                visible: root.dragId !== "" && root.dragHover !== null
                z: 8
                x: root.dragHover ? root.dragHover.col * (root.unitWidth + root.gap) : 0
                y: root.dragHover ? root.dragHover.row * (root.cardHeight + root.gap) : 0
                width: root.dragId ? Math.min(root.unitsOf(root.dragId).w, root.cols) * root.unitWidth + (Math.min(root.unitsOf(root.dragId).w, root.cols) - 1) * root.gap : root.unitWidth
                height: root.dragId ? root.cardH(root.dragId) : root.cardHeight
                radius: 14
                color: root.dragFit && root.dragFit.ok ? "#3030d158" : "#30ff453a"
                border.width: 2
                border.color: root.dragFit && root.dragFit.ok ? "#30d158" : "#ff453a"
            }
        }
        IslandText {
            visible: !root.cards.length
            anchors.centerIn: parent
            text: "No widgets on the shelf — press E or tap widgets to add some."
            secondary: true
        }
    }

    // Widget tray (edit mode)
    Item {
        id: tray
        visible: root.editing
        opacity: root.editing ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic } }
        x: root.pad; y: root.headerHeight + root.visibleCardsHeight + 10
        width: root.width - 2 * root.pad; height: root.trayHeight - 10
        Rectangle { anchors.fill: parent; radius: 18; color: "#0d0d0e"; border.color: "#1e1e21" }
        Row {
            anchors.centerIn: parent
            spacing: 6
            Repeater {
                model: root.catalog
                Item {
                    id: tile
                    required property var modelData
                    readonly property bool on: root.selected.indexOf(modelData.id) >= 0
                    width: 72; height: 64
                    activeFocusOnTab: root.editing
                    Keys.onReturnPressed: root.toggleCard(tile.modelData.id)
                    Keys.onSpacePressed: root.toggleCard(tile.modelData.id)
                    Rectangle {
                        id: tileIcon
                        anchors.horizontalCenter: parent.horizontalCenter; y: 4
                        width: 36; height: 36; radius: 10
                        color: tile.on ? tile.modelData.color : "#2c2c2e"
                        border.width: tileMouse.containsMouse || tile.activeFocus ? 2 : 0
                        border.color: tile.activeFocus ? Commons.Color.accent : "#f5f5f7"
                        Behavior on color { ColorAnimation { duration: Style.duration(150) } }
                        Glyph { anchors.centerIn: parent; text: tile.modelData.icon; size: 20; color: tile.on ? "#ffffff" : "#8e8e93" }
                        Rectangle {
                            visible: tile.on
                            anchors.right: parent.right; anchors.top: parent.top; anchors.margins: -4
                            width: 14; height: 14; radius: 7; color: "#30d158"
                            Glyph { anchors.centerIn: parent; text: "check"; size: 11; color: "#000000" }
                        }
                    }
                    IslandText {
                        anchors.top: tileIcon.bottom; anchors.topMargin: 5
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        text: tile.modelData.label; font.pixelSize: 10
                        color: tile.on ? "#f5f5f7" : Commons.Color.muted
                    }
                    MouseArea { id: tileMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.toggleCard(tile.modelData.id) }
                    Accessible.role: Accessible.CheckBox
                    Accessible.name: modelData.label
                    Accessible.checked: on
                }
            }
        }
    }

    // Header ⚙ Settings popover (lazy-instantiated when opened)
    Loader {
        id: settingsLoader
        active: root.settingsOpen
        z: 30
        anchors.right: parent.right; anchors.rightMargin: root.pad
        y: root.headerHeight + 2
        sourceComponent: Component {
            SettingsPopover {
                shelf: root
                onCloseRequested: root.settingsOpen = false
            }
        }
    }

    Component { id: approvalsCard; CardApprovals { shelf: root } }
    Component { id: nowCard; CardNowPlaying { shelf: root } }
    Component { id: focusCard; CardFocus { shelf: root } }
    Component { id: filesCard; CardFiles { shelf: root } }
    Component { id: meetingsCard; CardMeetings { shelf: root } }
    Component { id: clipCard; CardClipboard { shelf: root } }
    Component { id: agentsCard; CardAgents { shelf: root } }
    Component { id: prompterCard; CardTeleprompter { shelf: root } }
    Component { id: homelabCard; CardHomelabStudio { shelf: root } }
    Component { id: controlsCard; CardControls { shelf: root } }
}
