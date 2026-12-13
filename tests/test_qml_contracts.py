"""Source-level QML regression checks; these do not claim a Qt runtime smoke test."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class QmlContractTests(unittest.TestCase):
    def test_manifest_is_valid_v2_json(self):
        manifest = json.loads((ROOT / "manifest.json").read_text())
        self.assertEqual(manifest["id"], "io.github.joemc1470.omapill")
        self.assertEqual(manifest["version"], "2.0.0")
        for entry in manifest["entryPoints"].values():
            self.assertTrue((ROOT / entry).is_file(), f"Missing entryPoint {entry}")

    def test_zero_filedialog_anywhere_in_qml(self):
        for qml in sorted(ROOT.glob("*.qml")):
            text = qml.read_text()
            self.assertNotIn("FileDialog", text, f"Found FileDialog in {qml.name}")
            self.assertNotIn("QtQuick.Dialogs", text, f"Found QtQuick.Dialogs in {qml.name}")

    def test_zero_outback_bounce_anywhere_in_qml(self):
        for qml in sorted(ROOT.glob("*.qml")):
            text = qml.read_text()
            self.assertNotIn("Easing.OutBack", text, f"Found Easing.OutBack in {qml.name}")

    def test_omarchy_motion_style_duration_used_in_widget_and_shelf(self):
        widget = (ROOT / "Widget.qml").read_text()
        shelf = (ROOT / "Shelf.qml").read_text()
        self.assertIn("Style.duration(", widget)
        self.assertIn("Style.duration(", shelf)
        self.assertIn("enabled: Style.duration(1) > 0", widget)
        self.assertIn("Style.easeOut", widget)
        self.assertIn("Style.easeOut", shelf)
        self.assertIn("progress > 0.45", widget)

    def test_widget_zero_aim_top_edge_lazy_loaders_and_minute_clock(self):
        widget = (ROOT / "Widget.qml").read_text()
        # Mask extends to y = 0 via hitRegion
        self.assertIn("mask: Region { item: hitRegion }", widget)
        self.assertIn("id: hitRegion", widget)
        self.assertRegex(widget, r"id:\s*hitRegion[\s\S]{0,80}y:\s*0")
        # Lazy loaders for expanded modes
        for loader_id in ("shelfLoader", "quickAddLoader", "prompterLoader", "dropLoader", "helloLoader"):
            self.assertIn(f"id: {loader_id}", widget)
        # Minute-aligned clock timer (no unconditional 1000ms tick)
        self.assertIn("function msUntilNextMinute()", widget)
        # Vertical bar fallback trigger exists
        self.assertIn("id: verticalTrigger", widget)
        # Welcome greeting is default-off (opt-in only)
        self.assertIn("settings?.welcome !== true", widget)
        # Compact pill gestures wired
        self.assertIn("adjustBrightness", widget)
        self.assertIn("adjustVolume", widget)
        self.assertIn("openModeSwitcher", widget)
        self.assertIn("osdOpen:", widget)

    def test_shelf_gates_card_loaders_on_visibility_and_has_settings_and_modes(self):
        shelf = (ROOT / "Shelf.qml").read_text()
        self.assertIn("active: root.visible", shelf)
        self.assertIn("SettingsPopover", shelf)
        self.assertIn("CardHomelabStudio", shelf)
        self.assertIn('mode.set', shelf)
        self.assertIn('text: "Done"', shelf)
        self.assertTrue((ROOT / "SettingsPopover.qml").is_file())
        self.assertTrue((ROOT / "CardHomelabStudio.qml").is_file())

    def test_teleprompter_editor_is_not_bound_to_snapshot(self):
        source = (ROOT / "CardTeleprompter.qml").read_text()
        editor = source.split("C.TextArea {", 1)[1]
        assert not re.search(r"^\s*text:.*settings", editor, re.MULTILINE)
        assert "onSettingsChanged: syncSavedText()" in source
        assert "if (!draftDirty) area.text = saved;" in source
        assert "draftDirty = true" in editor
        assert re.search(r"if \(area\.text(?:\.slice\(0, 50000\))? === saved\) draftDirty = false;", source)
        assert "decodeURIComponent(" in source
        assert '"files.pick"' in source

    def test_teleprompter_save_acknowledges_the_persisted_text_limit(self):
        source = (ROOT / "CardTeleprompter.qml").read_text()
        sync = source.split("function syncSavedText() {", 1)[1].split("onSettingsChanged:", 1)[0]
        assert "if (area.text.slice(0, 50000) === saved) draftDirty = false;" in sync
        assert "if (!draftDirty) area.text = saved;" in sync
        assert 'service.setting("teleprompterText", area.text.slice(0, 50000))' in source

    def test_plex_rating_requires_matching_display_and_submits_identity(self):
        # Plexamp is merged into CardNowPlaying.qml in v2; verify the live-track rating guard is preserved.
        source = (ROOT / "CardNowPlaying.qml").read_text()
        assert "enabled: card.ratingMatches" in source
        for field, mpris in (("title", "trackTitle"), ("artist", "trackArtist"), ("album", "trackAlbum")):
            assert f"player.{mpris} === info.track.{field}" in source
        action = source.split('card.shelf.act("plexamp.like",', 1)[1].split("})", 1)[0]
        assert "ratingKey: card.info.track.ratingKey" in action
        assert "serverId: card.info.serverId" in action
        # Wide layout supported
        assert 'readonly property bool wide: cardSize === "w"' in source

    def test_missing_icon_font_collapses_glyphs_instead_of_showing_ligature_names(self):
        source = (ROOT / "Glyph.qml").read_text()
        assert 'Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0' in source
        assert "scale: fontAvailable ? 1 : 0" in source
        assert "font.pixelSize: fontAvailable ? size : 1" in source

    def test_shelf_height_is_capped_for_small_screens(self):
        assert "maxHeight: Math.min(notch.height - 24, Math.round(notch.height * 0.6))" in (ROOT / "Widget.qml").read_text()

    def test_quick_add_handles_all_day_tab_navigation(self):
        source = (ROOT / "QuickAdd.qml").read_text()
        self.assertIn("KeyNavigation.tab: root.allDay ? endField : startField", source)

    def test_approval_strip_exposes_actions_without_hover_gating_and_has_shortcuts(self):
        source = (ROOT / "ApprovalStrip.qml").read_text()
        self.assertNotIn("hovered ?", source)
        self.assertNotIn("root.hovered", source)
        self.assertIn('text: "Allow', source)
        self.assertIn('text: "Deny', source)
        self.assertIn('text: "Jump"', source)
        for key in ("Qt.Key_Y", "Qt.Key_N", "Qt.Key_D", "Qt.Key_Escape"):
            self.assertIn(key, source)

    def test_prompter_keyboard_shortcuts(self):
        source = (ROOT / "Prompter.qml").read_text()
        for key in ("Qt.Key_Space", "Qt.Key_Up", "Qt.Key_Down", "Qt.Key_R", "Qt.Key_Escape"):
            self.assertIn(key, source)

    def test_card_clipboard_wide_layout_and_progressive_disclosure(self):
        source = (ROOT / "CardClipboard.qml").read_text()
        self.assertIn('property string cardSize: "m"', source)
        self.assertIn('readonly property bool wide: cardSize === "w"', source)
        self.assertIn("function focusSearch()", source)

    def test_card_controls_dismantled_and_live_throttled(self):
        source = (ROOT / "CardControls.qml").read_text()
        self.assertNotIn("ToggleRow", source)
        self.assertNotIn("activity.refresh", source)
        self.assertNotIn("scripts/integrate.py", source)
        self.assertIn("interval: 50", source)

    def test_card_meetings_contrast_ink_and_clamped_tooltip(self):
        source = (ROOT / "CardMeetings.qml").read_text()
        self.assertIn("function contrastInk(", source)
        self.assertIn("Math.min(main.height - height", source)

    def test_drop_zones_multi_file_and_smart_contextual_tiles(self):
        source = (ROOT / "DropZones.qml").read_text()
        self.assertIn('service.command("drop.action", {action: "taildrop", files: pickingFiles', source)
        self.assertIn('action: kind, files: files', source)
        for peer in ("X13", "P14", "iPhone", "Tower"):
            self.assertIn(f'"{peer}"', source)
        for tile_id in ('"ocr"', '"zip"', '"slicer"'):
            self.assertIn(tile_id, source)

    def test_waveform_accepts_live_dictation_levels(self):
        source = (ROOT / "Waveform.qml").read_text()
        self.assertIn("property var levels: []", source)
        self.assertIn("!root.hasLiveLevels && root.playing && root.visible", source)

    def test_service_resilience_uri_decoding_and_delta_merge(self):
        source = (ROOT / "Service.qml").read_text()
        self.assertIn("decodeURIComponent(", source)
        self.assertIn("settlePendingOnExit", source)
        self.assertIn("[1000, 2000, 4000, 8000, 15000]", source)
        self.assertNotIn("<= 3", source)
        self.assertIn('message.type === "delta"', source)
        self.assertIn('message.type === "snapshot"', source)
        node = shutil.which("node")
        if node:
            script = (
                "const root = { snapshot: {connected: true, mode: {active: 'coding'}, fleet: {unreadMail: 0}}, restarts: 4 };\n"
                "function defaultSnapshot() { return {connected: false, mode: {active: 'coding'}, fleet: {unreadMail: 0}}; }\n"
                "function mergeDelta(patch) {\n"
                "  if (!patch || typeof patch !== 'object') return;\n"
                "  const next = Object.assign(defaultSnapshot(), root.snapshot || {});\n"
                "  for (const k of Object.keys(patch)) next[k] = patch[k];\n"
                "  root.snapshot = next; root.restarts = 0;\n"
                "}\n"
                "mergeDelta({fleet: {unreadMail: 3, alertLevel: 'urgent'}});\n"
                "console.log(JSON.stringify({connected: root.snapshot.connected, unread: root.snapshot.fleet.unreadMail, restarts: root.restarts}));"
            )
            res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
            out = json.loads(res.stdout)
            self.assertEqual(out, {"connected": True, "unread": 3, "restarts": 0})


class ShelfJsMixin:
    """Helpers that pull Shelf.qml's own JS function bodies out for running under node."""

    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        cls.source = (ROOT / "Shelf.qml").read_text()

    def extract(self, marker):
        source = self.source
        assert marker.endswith("{")
        i = source.index(marker) + len(marker) - 1
        depth, j = 0, i
        while True:
            if source[j] == "{": depth += 1
            elif source[j] == "}":
                depth -= 1
                if depth == 0: break
            j += 1
        return source[i + 1:j]

    def run_js(self, driver):
        if not self.node: self.skipTest("node not installed")
        preamble = (
            "const sizeUnits = {s:{w:1,h:1}, m:{w:2,h:1}, l:{w:2,h:2}, w:{w:4,h:1}};\n"
            "const allowedSizes = {files:['s','m'], nowplaying:['s','m','w'], plexamp:['m'], focus:['s','m'],\n"
            "  meetings:['l'], clipboard:['m','w'], agents:['m'], teleprompter:['m'], homelab:['m','w'], controls:['s','m']};\n"
            "const defaultSize = {files:'m', nowplaying:'m', plexamp:'m', focus:'m', meetings:'l',\n"
            "  clipboard:'m', agents:'m', teleprompter:'m', homelab:'m', controls:'s'};\n"
            "const gap = 10, cardHeight = 184, unitWidth = 175;\n"
            "let savedLayout = null;\n"
            "function setting(key, value) { savedLayout = value; }\n"
            "function sizeOf(id) {%s}\n" % self.extract("function sizeOf(id) {") +
            "function unitsOf(id) {%s}\n" % self.extract("function unitsOf(id) {") +
            "function slotOf(id) {%s}\n" % self.extract("function slotOf(id) {") +
            "function fitsAt(id, col, row) {%s}\n" % self.extract("function fitsAt(id, col, row) {") +
            "function saveLayout(next) {%s}\n" % self.extract("function saveLayout(next) {") +
            "function dropCard(id, col, row) {%s}\n" % self.extract("function dropCard(id, col, row) {") +
            "function canMove(id, dcol, drow) {%s}\n" % self.extract("function canMove(id, dcol, drow) {") +
            "function moveTo(id, dcol, drow) {%s}\n" % self.extract("function moveTo(id, dcol, drow) {") +
            "function canResize(id, size) {%s}\n" % self.extract("function canResize(id, size) {")
        )
        script = preamble + "\n".join(
            line + ("\nconst selected = Object.keys(layout);" if line.startswith("let layout") else "")
            for line in driver.split("\n"))
        result = subprocess.run([self.node, "-e", script], capture_output=True, text=True, timeout=5)
        if result.returncode != 0: self.fail(result.stderr)
        return json.loads(result.stdout)


class ShelfGridContractTests(ShelfJsMixin, unittest.TestCase):
    """Runs Shelf.qml's own free-placement JS under node."""

    def test_wide_card_on_narrow_cols2_terminates_cleanly(self):
        # Regression for Quickshell freeze: Wide (4-unit) card on narrow cols=2 screen must NOT infinite-loop.
        out = self.run_js(
            "let cards = ['nowplaying', 'clipboard', 'focus'], cols = 2;\n"
            "let layout = {nowplaying: [0, 0, 'w'], clipboard: [2, 0, 'w'], focus: [0, 1, 'm']};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        self.assertEqual(len(out["cards"]), 3)
        for c in out["cards"]:
            self.assertLessEqual(c["col"] + c["w"], 2)
            self.assertLessEqual(c["row"], 24)

    def test_move_to_swaps_adjacent_same_size_neighbor_and_refuses_incompatible(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus', 'meetings'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], focus: [2, 0, 'm'], meetings: [4, 0, 'l']};\n"
            "let placed;\n"
            "function recompute() { placed = (function() {%s})(); }\n" % self.extract("readonly property var placed: {") +
            "recompute();\n"
            "const canSwap = canMove('nowplaying', 2, 0);\n"
            "const canHitLarge = canMove('focus', 2, 0);\n"
            "moveTo('nowplaying', 2, 0);\n"
            "console.log(JSON.stringify({canSwap, canHitLarge, savedLayout}));"
        )
        self.assertTrue(out["canSwap"])
        self.assertFalse(out["canHitLarge"])
        self.assertEqual(out["savedLayout"]["nowplaying"][:2], [2, 0])
        self.assertEqual(out["savedLayout"]["focus"][:2], [0, 0])

    def test_default_placement_packs_a_large_card_beside_mediums(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus', 'meetings', 'files', 'clipboard'], cols = 6, layout = {};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        spots = {p["id"]: (p["row"], p["col"]) for p in out["cards"]}
        self.assertEqual(spots, {"nowplaying": (0, 0), "focus": (0, 2), "meetings": (0, 4),
                                  "files": (1, 0), "clipboard": (1, 2)})
        self.assertEqual(out["rows"], 2)
        meetings = next(p for p in out["cards"] if p["id"] == "meetings")
        self.assertEqual((meetings["w"], meetings["h"]), (2, 2))

    def test_saved_slot_is_kept_even_out_of_card_order(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus'], cols = 6, layout = {focus: [4, 0, 'm']};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        spots = {p["id"]: (p["row"], p["col"]) for p in out["cards"]}
        self.assertEqual(spots, {"focus": (0, 4), "nowplaying": (0, 0)})

    def test_card_without_a_saved_slot_falls_back_to_first_free(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus'], cols = 6, layout = {nowplaying: [2, 0, 'm']};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        spots = {p["id"]: (p["row"], p["col"]) for p in out["cards"]}
        self.assertEqual(spots, {"nowplaying": (0, 2), "focus": (0, 0)})

    def test_narrow_screen_reflows_a_saved_card_without_touching_the_saved_layout(self):
        out = self.run_js(
            "let cards = ['focus'], cols = 2, layout = {focus: [4, 0, 'm']};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        self.assertEqual((out["cards"][0]["row"], out["cards"][0]["col"]), (0, 0))

    def test_drop_on_an_occupied_same_size_slot_swaps_both_cards(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], focus: [2, 0, 'm']};\n"
            "let placed;\n"
            "function recompute() { placed = (function() {%s})(); }\n" % self.extract("readonly property var placed: {") +
            "recompute();\n"
            "dropCard('nowplaying', 2, 0);\n"
            "console.log(JSON.stringify(savedLayout));"
        )
        self.assertEqual(out["nowplaying"][:2], [2, 0])
        self.assertEqual(out["focus"][:2], [0, 0])

    def test_drop_that_would_overlap_an_incompatible_size_is_refused(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'meetings'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], meetings: [2, 0, 'l']};\n"
            "let placed;\n"
            "function recompute() { placed = (function() {%s})(); }\n" % self.extract("readonly property var placed: {") +
            "recompute();\n"
            "dropCard('nowplaying', 2, 0);\n"
            "console.log(JSON.stringify(savedLayout));"
        )
        self.assertIsNone(out)

    def test_resize_into_an_overlap_is_refused(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], focus: [2, 0, 'm']};\n"
            "let placed;\n"
            "function recompute() { placed = (function() {%s})(); }\n" % self.extract("readonly property var placed: {") +
            "recompute();\n"
            "console.log(JSON.stringify({blocked: !canResize('nowplaying', 'w'), ok: canResize('focus', 's')}));"
        )
        self.assertTrue(out["blocked"])
        self.assertTrue(out["ok"])


class ShelfLayoutSaveTests(ShelfJsMixin, unittest.TestCase):
    def test_save_drops_slots_for_cards_not_on_the_shelf(self):
        if not self.node: self.skipTest("node not installed")
        script = (
            "let saved = null; function setting(k, v) { saved = v; }\n"
            "const selected = ['meetings', 'nowplaying'];\n"
            "function saveLayout(next) {%s}\n" % self.extract("function saveLayout(next) {") +
            "saveLayout({meetings: [1, 0, 'l'], nowplaying: [3, 0, 's'], controls: [1, 0, 's'], approvals: [0, 0, 'm']});\n"
            "console.log(JSON.stringify(saved));"
        )
        out = subprocess.run([self.node, "-e", script], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), {"meetings": [1, 0, "l"], "nowplaying": [3, 0, "s"]})
