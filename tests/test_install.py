import importlib.util
import json
import re
from pathlib import Path
from unittest.mock import patch

import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("omapill_install", ROOT / "scripts/install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def assert_qml_closure(stage):
    local_types = {p.stem for p in ROOT.glob("*.qml")}
    for entry in json.loads((stage / "manifest.json").read_text())["entryPoints"].values():
        assert (stage / entry).is_file()
    for source in stage.glob("*.qml"):
        for name in re.findall(r"\b([A-Z]\w*)\s*\{", source.read_text()):
            if name in local_types:
                assert (stage / (name + ".qml")).is_file(), (source.name, name)
    assert {p.name for p in stage.glob("*.qml")} == {p.name for p in ROOT.glob("*.qml")}


class InstallTests(unittest.TestCase):
    def test_install_stages_complete_qml_before_replacing_destination(self):
        for update in (False, True):
            with self.subTest(update=update), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                dest = tmp_path / ".config/omarchy/plugins" / installer.ID
                if update:
                    dest.mkdir(parents=True)
                    (dest / "previous").write_text("keep for rollback")

                def validate(command, **kwargs):
                    stage = Path(command[-1])
                    assert_qml_closure(stage)
                    if stage.name == "staged-plugin" and update:
                        assert (dest / "previous").read_text() == "keep for rollback"

                with patch.object(installer.sys, "platform", "linux"), patch.object(installer.sys, "argv", ["install.py"]), \
                     patch.object(installer.Path, "home", return_value=tmp_path), patch.dict(installer.os.environ), \
                     patch.object(installer.subprocess, "run", side_effect=validate):
                    installer.main()
                assert_qml_closure(dest)
                if update:
                    assert next((tmp_path / ".local/state/omapill/backups").glob("*/plugin/previous")).read_text() == "keep for rollback"


    def test_incomplete_qml_stage_is_rejected_before_replacing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / ".config/omarchy/plugins" / installer.ID
            dest.mkdir(parents=True)
            (dest / "previous").write_text("keep")
            copy = installer.shutil.copy2

            def omit_shelf(source, target, **kwargs):
                if Path(source).name != "Shelf.qml":
                    return copy(source, target, **kwargs)

            with patch.object(installer.sys, "platform", "linux"), patch.object(installer.sys, "argv", ["install.py"]), \
                 patch.object(installer.Path, "home", return_value=tmp_path), patch.dict(installer.os.environ), \
                 patch.object(installer.shutil, "copy2", side_effect=omit_shelf), patch.object(installer.subprocess, "run"):
                with self.assertRaisesRegex(RuntimeError, "Shelf.qml"):
                    installer.main()
            assert (dest / "previous").read_text() == "keep"
