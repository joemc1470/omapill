import QtQuick
import QtQuick.Controls as C
import QtQuick.Shapes as Shapes

// The expanded shelf: widget cards side by side + the widget tray to choose them.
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

    // Optional integrations (off by default) only offer their card once enabled in settings.
    readonly property bool plexampOn: snapshot.settings?.plexamp === true
    readonly property var catalog: allCards.filter(c => c.id !== "plexamp" || plexampOn)
    readonly property var allCards: [
        {id: "files", label: "File Tray", icon: "folder", color: "#0a84ff"},
        {id: "nowplaying", label: "Now Playing", icon: "music_note", color: "#ff375f"},
        {id: "plexamp", label: "Plexamp", icon: "album", color: "#e5a00d"},
        {id: "focus", label: "Focus", icon: "timer", color: "#ff9f0a"},
        {id: "meetings", label: "Calendar", icon: "event", color: "#ff453a"},
        {id: "clipboard", label: "Clipboard", icon: "content_paste", color: "#64d2ff"},
        {id: "agents", label: "Agents", icon: "smart_toy", color: "#bf5af2"},
        {id: "teleprompter", label: "Teleprompter", icon: "subtitles", color: "#30d158"},
        {id: "controls", label: "Controls", icon: "tune", color: "#8e8e93"}
    ]
    // Known cards (keys) — every card is one standard column wide.
    readonly property var widths: ({approvals: 1, nowplaying: 1, plexamp: 1, focus: 1, files: 1, meetings: 1, clipboard: 1, agents: 1, teleprompter: 1, controls: 1})

    // ---- Sizes: the grid is in half-column units (unitWidth wide, cardHeight tall). A card is
    // iOS-widget-style Small (1x1) / Medium (2x1, the old single size) / Large (2x2) / Wide (4x1).
    // Each card declares which sizes it actually has adapted layouts for, and a default.
    readonly property var sizeUnits: ({s: {w: 1, h: 1}, m: {w: 2, h: 1}, l: {w: 2, h: 2}, w: {w: 4, h: 1}})
    readonly property var allowedSizes: ({
        files: ["s", "m"], nowplaying: ["s", "m", "w"], plexamp: ["m"], focus: ["s", "m"],
        meetings: ["l"], clipboard: ["m", "w"], agents: ["m"], teleprompter: ["m"], controls: ["s", "m"]
    })
    readonly property var defaultSize: ({
        files: "m", nowplaying: "m", plexamp: "m", focus: "m", meetings: "l",
        clipboard: "m", agents: "m", teleprompter: "m", controls: "s"
    })
    function sizeLabel(s) { return ({s: "S", m: "M", l: "L", w: "W"})[s] || "M"; }
    function sizeOf(id) {
        const saved = layout[id];
        const picked = Array.isArray(saved) && saved.length === 3 ? saved[2] : null;
        const allowed = allowedSizes[id] || ["m"];
        return (picked && allowed.indexOf(picked) >= 0) ? picked : (defaultSize[id] || "m");
    }
    function unitsOf(id) { return sizeUnits[sizeOf(id)] || sizeUnits.m; }
    // Height in grid units: Medium/Small/Wide = one row, Large = two rows plus the gap between them.
    function span(id) { return unitsOf(id).h; }
    function cardH(id) { const h = span(id); return h * cardHeight + (h - 1) * gap; }
    readonly property var defaults: ["nowplaying", "focus"]
    readonly property var selected: {
        const saved = snapshot.settings?.shelfCards;
        return Array.isArray(saved) ? saved.filter(id => widths[id] !== undefined && (id !== "plexamp" || plexampOn)) : defaults;
    }
    property string extra: ""          // card revealed by a drop/summon without changing the saved set
    property bool editing: false
    readonly property int approvalsCount: (snapshot.approvals || []).length
    // Pending approvals always show, whatever cards are chosen.
    readonly property var cards: (approvalsCount ? ["approvals"] : []).concat(selected).concat(extra && selected.indexOf(extra) < 0 ? [extra] : [])

    readonly property int pad: 16
    readonly property int gap: 10
    readonly property int headerHeight: 38
    readonly property int cardHeight: 184
    readonly property int trayHeight: 86
    readonly property int colWidth: 360        // a full (Medium-wide) card, kept for the tray math below
    readonly property int unitWidth: (colWidth - gap) / 2   // one half-column grid unit = 175px
    // Up to three full-card columns, fewer when the screen is narrow (no horizontal scroll) — then
    // doubled into half-column units so Small/Wide cards can share a row with a Medium one.
    readonly property int maxFullCols: Math.max(1, Math.min(3, Math.floor((maxWidth - 2 * pad + gap) / (colWidth + gap))))
    readonly property int unitCols: maxFullCols * 2
    // Outside edit mode the grid is only as wide as the cards need (so one small card doesn't
    // stretch across the whole panel); in edit mode it opens to the full width so empty space
    // to drag into is visible.
    readonly property int cols: editing ? unitCols : Math.max(1, Math.min(unitCols, cards.reduce((a, id) => a + unitsOf(id).w, 0)))

    // Saved free-placement slots: {cardId: [col, row]} or {cardId: [col, row, size]}.
    readonly property var layout: {
        const saved = snapshot.settings?.shelfLayout;
        return (saved && typeof saved === "object" && !Array.isArray(saved)) ? saved : ({});
    }
    // Grid placement: a card with a saved slot that still fits (in range, not overlapping an
    // earlier card) keeps it; every other card takes the first free slot (top-left first, skipping
    // cells pinned cards hold) in card order, so a pinned layout never gets quietly reshuffled.
    readonly property var placed: {
        const used = [];   // used[row][col] -> true
        const free = (r, c, w, h) => {
            if (c < 0 || r < 0 || c + w > cols) return false;
            for (let dr = 0; dr < h; dr++) for (let dc = 0; dc < w; dc++) if (used[r + dr] && used[r + dr][c + dc]) return false;
            return true;
        };
        const mark = (r, c, w, h) => { for (let dr = 0; dr < h; dr++) { used[r + dr] = used[r + dr] || []; for (let dc = 0; dc < w; dc++) used[r + dr][c + dc] = true; } };
        const slots = {};
        const fallback = [];
        let rowsUsed = 0;
        for (const id of cards) {
            const u = unitsOf(id);
            const saved = id !== "approvals" ? layout[id] : undefined;
            if (Array.isArray(saved) && saved.length >= 2 && Number.isInteger(saved[0]) && Number.isInteger(saved[1]) && free(saved[1], saved[0], u.w, u.h)) {
                mark(saved[1], saved[0], u.w, u.h);
                slots[id] = {row: saved[1], col: saved[0], w: u.w, h: u.h};
                rowsUsed = Math.max(rowsUsed, saved[1] + u.h);
            } else fallback.push(id);
        }
        for (const id of fallback) {
            const u = unitsOf(id);
            let r = 0, c = 0, found = false;
            while (!found) {
                for (c = 0; c <= cols - u.w && !found; c++) if (free(r, c, u.w, u.h)) found = true;
                if (!found) { r++; c = 0; } else c--;   // undo the for loop's post-increment past the hit
            }
            mark(r, c, u.w, u.h);
            slots[id] = {row: r, col: c, w: u.w, h: u.h};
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
    // Whether `id` (at its current size) would fit at (col, row): ok with no overlap, ok with the
    // single same-size card it would swap with, or refused (off-grid or an incompatible overlap).
    function fitsAt(id, col, row) {
        const u = unitsOf(id);
        if (col < 0 || row < 0 || col + u.w > cols) return {ok: false, swapWith: null};
        const occupants = new Set();
        for (const p of placed.cards) {
            if (p.id === id) continue;
            for (let dr = 0; dr < p.h; dr++) for (let dc = 0; dc < p.w; dc++)
                for (let er = 0; er < u.h; er++) for (let ec = 0; ec < u.w; ec++)
                    if (p.col + dc === col + ec && p.row + dr === row + er) occupants.add(p.id);
        }
        if (occupants.size === 0) return {ok: true, swapWith: null};
        if (occupants.size === 1) {
            const otherId = [...occupants][0];
            const ou = unitsOf(otherId);
            if (ou.w === u.w && ou.h === u.h) return {ok: true, swapWith: otherId};
        }
        return {ok: false, swapWith: null};
    }
    // Only save slots for cards on the shelf now: stale slots of removed cards (or the pinned
    // approvals card) would overlap and make the bridge reject the whole layout as invalid.
    function saveLayout(next) {
        const keep = {};
        for (const id of selected) if (next[id]) keep[id] = next[id];
        setting("shelfLayout", keep);
    }
    function dropCard(id, col, row) {
        const fit = fitsAt(id, col, row);
        if (!fit.ok) return;   // refuse: nothing saved, the card springs back to its old slot
        const current = slotOf(id);
        const next = Object.assign({}, layout);
        next[id] = [col, row, sizeOf(id)];
        if (fit.swapWith && current) next[fit.swapWith] = [current.col, current.row, sizeOf(fit.swapWith)];
        saveLayout(next);
    }
    // Accessible fallback for drag: nudge a card to an adjacent free cell.
    function canMove(id, dcol, drow) {
        const spot = slotOf(id);
        if (!spot) return false;
        const fit = fitsAt(id, spot.col + dcol, spot.row + drow);
        return fit.ok && !fit.swapWith;
    }
    function moveTo(id, dcol, drow) {
        if (!canMove(id, dcol, drow)) return;
        const spot = slotOf(id);
        const next = Object.assign({}, layout);
        next[id] = [spot.col + dcol, spot.row + drow, sizeOf(id)];
        saveLayout(next);
    }
    function canResize(id, size) {
        const spot = slotOf(id);
        if (!spot) return false;
        const u = sizeUnits[size];
        if (!u) return false;
        for (const p of placed.cards) {
            if (p.id === id) continue;
            for (let dr = 0; dr < p.h; dr++) for (let dc = 0; dc < p.w; dc++)
                for (let er = 0; er < u.h; er++) for (let ec = 0; ec < u.w; ec++)
                    if (p.col + dc === spot.col + ec && p.row + dr === spot.row + er) return false;
        }
        return spot.col + u.w <= cols;
    }
    function resizeCard(id, size) {
        if (!canResize(id, size)) return;
        const spot = slotOf(id);
        const next = Object.assign({}, layout);
        next[id] = [spot.col, spot.row, size];
        saveLayout(next);
    }

    // Drag state (edit mode only): which card is being dragged and the cell it's hovering.
    property string dragId: ""
    property var dragHover: null   // {col, row}
    readonly property var dragFit: (dragId && dragHover) ? fitsAt(dragId, dragHover.col, dragHover.row) : null
    // Cells with nothing in them, including one extra empty row below the lowest card, so "open
    // space" is visible while choosing where to drop something.
    readonly property int editRows: Math.max(placed.rows, 1) + 1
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
    readonly property int trayWidth: catalog.length * 72 + (catalog.length - 1) * 6 + 56
    readonly property int chromeHeight: headerHeight + pad + (editing ? trayHeight : 0)
    // Opens to the grid: up to 3 wide and 2 rows deep (1 row of cards = 1 row tall); more rows scroll.
    readonly property int visibleCardsHeight: Math.max(Math.min(cardsHeight, cardHeight), Math.min(cardsHeight, 2 * cardHeight + gap, maxHeight - chromeHeight))
    readonly property int preferredWidth: Math.min(maxWidth, pad * 2 + Math.max(cards.length ? cardsWidth : 320, editing ? trayWidth : 0, 460))
    readonly property int preferredHeight: chromeHeight + visibleCardsHeight

    function act(op, data) { interacted(); if (service) service.command(op, data || {}); }
    function setting(key, value) { interacted(); if (service) service.setting(key, value); }
    function reveal(card) {
        if (!card) return;
        extra = card;
        Qt.callLater(() => {
            const spot = placed.cards.find(p => p.id === card);
            const top = spot ? spot.y : 0;
            strip.contentY = Math.max(0, Math.min(top, strip.contentHeight - strip.height));
        });
    }
    function reset() { extra = ""; editing = false; }
    function toggleCard(id) {
        const next = selected.indexOf(id) >= 0 ? selected.filter(x => x !== id) : selected.concat([id]);
        if (extra === id) extra = "";
        setting("shelfCards", next);
    }

    // Header (sits in the notch band over the bar)
    Item {
        id: header
        x: root.pad + 4; width: root.width - 2 * root.pad - 8
        height: root.headerHeight
        Row {
            anchors.verticalCenter: parent.verticalCenter
            spacing: 7
            Rectangle { width: 7; height: 7; radius: 3.5; anchors.verticalCenter: parent.verticalCenter
                        color: root.approvalsCount ? "#ff453a" : (root.snapshot.connected ? "#30d158" : "#8e8e93") }
            IslandText { text: root.approvalsCount ? "Needs you" : (root.snapshot.connected ? "OmaPill" : "Connecting…"); font.pixelSize: 12; font.weight: Font.DemiBold
                         color: root.approvalsCount ? "#ff6961" : "#d1d1d6"; anchors.verticalCenter: parent.verticalCenter }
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
            spacing: 2
            IconButton { icon: "widgets"; size: 26; iconSize: 16; tint: "#8e8e93"; active: root.editing; activeTint: "#f5f5f7"; Accessible.name: "Choose widgets"
                         onClicked: { root.editing = !root.editing; root.interacted(); } }
            IconButton { icon: "push_pin"; size: 26; iconSize: 15; tint: "#8e8e93"; active: root.pinned; activeTint: "#ff9f0a"; filled: root.pinned; Accessible.name: root.pinned ? "Unpin" : "Pin open"
                         onClicked: root.pinToggled() }
            IconButton { icon: "close"; size: 26; iconSize: 16; tint: "#8e8e93"; Accessible.name: "Close OmaPill"; onClicked: root.closeRequested() }
        }
    }

    // Cards: a free-placement grid of half-column units; vertical scroll only past the height cap.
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

            // Empty-cell outlines (edit mode only), drawn behind the cards.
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
                model: root.placed.cards
                Loader {
                            id: cardLoader
                            required property var modelData
                            readonly property string cardId: modelData.id
                            property string wantedSize: root.sizeOf(cardId)
                            x: modelData.x + (root.dragId === cardId ? dragArea.offsetX : 0)
                            y: modelData.y + (root.dragId === cardId ? dragArea.offsetY : 0)
                            width: modelData.pw; height: modelData.ph
                            opacity: root.dragId === cardId ? 0.35 : 1
                            Behavior on x { enabled: root.dragId !== cardId; NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                            Behavior on y { enabled: root.dragId !== cardId; NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                            sourceComponent: ({approvals: approvalsCard, nowplaying: nowCard, plexamp: plexCard, focus: focusCard, files: filesCard, meetings: meetingsCard,
                                               clipboard: clipCard, agents: agentsCard, teleprompter: prompterCard, controls: controlsCard})[cardId] || null
                            onLoaded: if (item && "cardSize" in item) item.cardSize = wantedSize
                            onWantedSizeChanged: if (item && "cardSize" in item) item.cardSize = wantedSize
                            // Drag to any open cell while choosing widgets; the approvals card is pinned.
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
                                // Track the pointer in grid coordinates: this item moves with the drag,
                                // so local mouse.x would feed back into itself and jitter.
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
                            // Press and hold any widget to start arranging (iOS-style); then drag it.
                            TapHandler {
                                enabled: !root.editing
                                longPressThreshold: 0.45
                                gesturePolicy: TapHandler.DragThreshold
                                onLongPressed: { root.editing = true; root.interacted(); }
                            }
                            // Reorder + resize controls, only while choosing widgets.
                            Rectangle {
                                readonly property int pos: root.selected.indexOf(parent.cardId)
                                readonly property var sizes: root.allowedSizes[parent.cardId] || ["m"]
                                visible: root.editing && pos >= 0
                                z: 10
                                anchors.top: parent.top; anchors.horizontalCenter: parent.horizontalCenter; anchors.topMargin: 6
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
                                                IslandText { anchors.centerIn: parent; text: root.sizeLabel(parent.modelData); font.pixelSize: 9; font.weight: Font.DemiBold
                                                             color: parent.on ? "#ffffff" : (parent.fits ? "#d1d1d6" : "#6b4040") }
                                                MouseArea { anchors.fill: parent; enabled: parent.fits && !parent.on; cursorShape: Qt.PointingHandCursor
                                                            onClicked: root.resizeCard(parent.cardId, parent.modelData) }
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

            // Drop-target highlight: green where the dragged card would land, red where it would refuse.
            Rectangle {
                visible: root.dragId !== "" && root.dragHover !== null
                z: 8
                x: root.dragHover ? root.dragHover.col * (root.unitWidth + root.gap) : 0
                y: root.dragHover ? root.dragHover.row * (root.cardHeight + root.gap) : 0
                width: root.dragId ? root.unitsOf(root.dragId).w * root.unitWidth + (root.unitsOf(root.dragId).w - 1) * root.gap : root.unitWidth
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
            text: "No widgets on the shelf — tap ▦ to add some."
            secondary: true
        }
    }

    // Widget tray (Droppy "customize" row)
    Item {
        id: tray
        visible: root.editing
        opacity: root.editing ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 160 } }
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
                    Rectangle {
                        id: tileIcon
                        anchors.horizontalCenter: parent.horizontalCenter; y: 4
                        width: 36; height: 36; radius: 10
                        color: tile.on ? tile.modelData.color : "#2c2c2e"
                        border.width: tileMouse.containsMouse ? 2 : 0; border.color: "#f5f5f7"
                        Behavior on color { ColorAnimation { duration: 150 } }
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
                        color: tile.on ? "#f5f5f7" : "#8e8e93"
                    }
                    MouseArea { id: tileMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.toggleCard(tile.modelData.id) }
                    Accessible.role: Accessible.CheckBox
                    Accessible.name: modelData.label
                    Accessible.checked: on
                }
            }
            IconButton { icon: "check"; size: 36; iconSize: 20; fill: "#0a84ff"; tint: "#ffffff"; anchors.verticalCenter: parent.verticalCenter; Accessible.name: "Done"
                         onClicked: { root.editing = false; root.interacted(); } }
        }
    }

    Component { id: approvalsCard; CardApprovals { shelf: root } }
    Component { id: nowCard; CardNowPlaying { shelf: root } }
    Component { id: plexCard; CardPlexamp { shelf: root } }
    Component { id: focusCard; CardFocus { shelf: root } }
    Component { id: filesCard; CardFiles { shelf: root } }
    Component { id: meetingsCard; CardMeetings { shelf: root } }
    Component { id: clipCard; CardClipboard { shelf: root } }
    Component { id: agentsCard; CardAgents { shelf: root } }
    Component { id: prompterCard; CardTeleprompter { shelf: root } }
    Component { id: controlsCard; CardControls { shelf: root } }
}
