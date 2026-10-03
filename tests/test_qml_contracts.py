"""Source-level QML regression checks; these do not claim a Qt runtime smoke test."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]



class QmlContractTests(unittest.TestCase):
    def test_teleprompter_editor_is_not_bound_to_snapshot(self):
        source = (ROOT / "CardTeleprompter.qml").read_text()
        editor = source.split("C.TextArea {", 1)[1]
        assert not re.search(r"^\s*text:.*settings", editor, re.MULTILINE)
        # Settings may initialize/acknowledge the editor, but cannot replace a draft.
        assert "onSettingsChanged: syncSavedText()" in source
        assert "if (!draftDirty) area.text = saved;" in source
        assert "draftDirty = true" in editor
        assert re.search(r"if \(area\.text(?:\.slice\(0, 50000\))? === saved\) draftDirty = false;", source)


    def test_teleprompter_save_acknowledges_the_persisted_text_limit(self):
        source = (ROOT / "CardTeleprompter.qml").read_text()
        sync = source.split("function syncSavedText() {", 1)[1].split("onSettingsChanged:", 1)[0]
        # The acknowledgement must compare the same prefix that save() persists;
        # otherwise a 50,001-character paste stays dirty and hides remote updates.
        assert "if (area.text.slice(0, 50000) === saved) draftDirty = false;" in sync
        assert "if (!draftDirty) area.text = saved;" in sync
        assert 'service.setting("teleprompterText", area.text.slice(0, 50000))' in source


    def test_plex_rating_requires_matching_display_and_submits_identity(self):
        source = (ROOT / "CardPlexamp.qml").read_text()
        assert "enabled: card.ratingMatches" in source
        for field, mpris in (("title", "trackTitle"), ("artist", "trackArtist"), ("album", "trackAlbum")):
            assert f"player.{mpris} === info.track.{field}" in source
        action = source.split('card.shelf.act("plexamp.like",', 1)[1].split("})", 1)[0]
        assert "ratingKey: card.info.track.ratingKey" in action
        assert "serverId: card.info.serverId" in action

    def test_missing_icon_font_collapses_glyphs_instead_of_showing_ligature_names(self):
        source = (ROOT / "Glyph.qml").read_text()
        assert 'Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0' in source
        assert "scale: fontAvailable ? 1 : 0" in source
        assert "font.pixelSize: fontAvailable ? size : 1" in source

    def test_shelf_height_is_capped_for_small_screens(self):
        # A 1280x800 laptop: the shelf must stay at or under ~60% of the screen.
        assert "maxHeight: Math.min(notch.height - 24, Math.round(notch.height * 0.6))" in (ROOT / "Widget.qml").read_text()

    def test_move_to_only_shifts_a_card_into_an_adjacent_free_cell(self):
        source = (ROOT / "Shelf.qml").read_text()
        move = source.split("function moveTo(id, dcol, drow) {", 1)[1].split("function canResize", 1)[0]
        assert "if (!canMove(id, dcol, drow)) return;" in move
        assert 'next[id] = [spot.col + dcol, spot.row + drow, sizeOf(id)];' in move
        assert 'saveLayout(next);' in move
        assert "visible: root.editing && pos >= 0" in source


class ShelfJsMixin:
    """Helpers that pull Shelf.qml's own JS function bodies out for running under node.

    A mixin (no test methods) so each TestCase that uses it runs only its own tests."""

    @classmethod
    def setUpClass(cls):
        import shutil
        cls.node = shutil.which("node")
        cls.source = (ROOT / "Shelf.qml").read_text()

    def extract(self, marker):
        """marker must end with the block's opening "{"; returns everything up to its matching "}"."""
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
        import json, subprocess
        if not self.node: self.skipTest("node not installed")
        preamble = (
            "const sizeUnits = {s:{w:1,h:1}, m:{w:2,h:1}, l:{w:2,h:2}, w:{w:4,h:1}};\n"
            "const allowedSizes = {files:['s','m'], nowplaying:['s','m','w'], plexamp:['m'], focus:['s','m'],\n"
            "  meetings:['l'], clipboard:['m','w'], agents:['m'], teleprompter:['m'], controls:['s','m']};\n"
            "const defaultSize = {files:'m', nowplaying:'m', plexamp:'m', focus:'m', meetings:'l',\n"
            "  clipboard:'m', agents:'m', teleprompter:'m', controls:'s'};\n"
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
            "function canResize(id, size) {%s}\n" % self.extract("function canResize(id, size) {")
        )
        # The shelf only saves slots for on-shelf cards; drivers' cards are all on the shelf.
        script = preamble + "\n".join(
            line + ("\nconst selected = Object.keys(layout);" if line.startswith("let layout") else "")
            for line in driver.split("\n"))
        result = subprocess.run([self.node, "-e", script], capture_output=True, text=True)
        if result.returncode != 0: self.fail(result.stderr)
        return json.loads(result.stdout)


class ShelfGridContractTests(ShelfJsMixin, unittest.TestCase):
    """Runs Shelf.qml's own free-placement JS (placed/fitsAt/dropCard/...) under node.

    These extract the real function bodies out of Shelf.qml rather than re-implementing the
    algorithm, so a change to the grid logic in the QML is exercised here too (skipped without
    node)."""

    def test_default_placement_packs_a_large_card_beside_mediums(self):
        # No saved layout: five Medium/Large cards pack left-to-right, top-to-bottom, matching
        # the pre-free-placement behaviour (in half-column units: a "full column" is 2 units).
        out = self.run_js(
            "let cards = ['nowplaying', 'focus', 'meetings', 'files', 'clipboard'], cols = 6, layout = {};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        spots = {p["id"]: (p["row"], p["col"]) for p in out["cards"]}
        self.assertEqual(spots, {"nowplaying": (0, 0), "focus": (0, 2), "meetings": (0, 4),
                                  "files": (1, 0), "clipboard": (1, 2)})
        self.assertEqual(out["rows"], 2)   # meetings (Large) spans rows 0-1 in units 4-5
        meetings = next(p for p in out["cards"] if p["id"] == "meetings")
        self.assertEqual((meetings["w"], meetings["h"]), (2, 2))

    def test_saved_slot_is_kept_even_out_of_card_order(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus'], cols = 6, layout = {focus: [4, 0, 'm']};\n"
            "function placed() {%s}\n" % self.extract("readonly property var placed: {") +
            "console.log(JSON.stringify(placed()));"
        )
        spots = {p["id"]: (p["row"], p["col"]) for p in out["cards"]}
        # focus pinned at col 4; nowplaying falls back to the first free slot, col 0.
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
        # Saved at col 4 of a 6-unit grid; a narrower screen only offers 2 units (cols=2).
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
            # nowplaying (Medium, 2x1) dropped onto meetings' slot (Large, 2x2) must refuse: sizes differ.
            "dropCard('nowplaying', 2, 0);\n"
            "console.log(JSON.stringify(savedLayout));"
        )
        self.assertIsNone(out)   # setting() was never called

    def test_resize_into_an_overlap_is_refused(self):
        out = self.run_js(
            "let cards = ['nowplaying', 'focus'], cols = 6;\n"
            "let layout = {nowplaying: [0, 0, 'm'], focus: [2, 0, 'm']};\n"
            "let placed;\n"
            "function recompute() { placed = (function() {%s})(); }\n" % self.extract("readonly property var placed: {") +
            "recompute();\n"
            # Growing nowplaying to Wide (4 units) from col 0 would overlap focus at col 2.
            "console.log(JSON.stringify({blocked: !canResize('nowplaying', 'w'), ok: canResize('focus', 's')}));"
        )
        self.assertTrue(out["blocked"])
        self.assertTrue(out["ok"])



class ShelfLayoutSaveTests(ShelfJsMixin, unittest.TestCase):
    def test_save_drops_slots_for_cards_not_on_the_shelf(self):
        # Regression: a removed card's stale slot overlapped the drop target,
        # so the bridge rejected the whole layout. Only on-shelf cards may be saved.
        import json, subprocess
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
