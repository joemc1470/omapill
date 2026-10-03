"""Keep regression coverage reachable through README's unittest command."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def suite_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from suite_ids(test)
        else:
            yield test.id()


class DocumentedRunnerTests(unittest.TestCase):
    def test_documented_unittest_runner_collects_regression_modules(self):
        self.assertIn("python3 -B -m unittest discover -s tests -q", (ROOT / "README.md").read_text())
        collected = set(suite_ids(unittest.TestLoader().discover(str(ROOT / "tests"))))
        expected = {
            "test_plexamp": {"test_lan_timeline_accepts_advertised_plex_direct_alias"},
            "test_audit_bridge": {"test_play_discovery_and_playback_leave_event_loop_responsive"},
            "test_install": {"test_install_stages_complete_qml_before_replacing_destination",
                             "test_incomplete_qml_stage_is_rejected_before_replacing_destination"},
            "test_plex_tokens": {"test_latest_write_in_one_log_wins", "test_sequence_wins_across_files_and_table_records",
                                 "test_delete_and_logout_overwrite_do_not_resurrect_old_token",
                                 "test_fragmented_and_utf16_account_write", "test_truncated_latest_record_does_not_invent_a_write",
                                 "test_fragmented_record_across_physical_log_block_boundary",
                                 "test_table_prefix_compression_reconstructs_account_key"},
            "test_qml_contracts": {"test_teleprompter_editor_is_not_bound_to_snapshot",
                                  "test_teleprompter_save_acknowledges_the_persisted_text_limit",
                                  "test_plex_rating_requires_matching_display_and_submits_identity"},
        }
        for module, names in expected.items():
            with self.subTest(module=module):
                found = {identity.rsplit(".", 1)[-1] for identity in collected if identity.startswith(module + ".")}
                self.assertFalse(names - found, f"unittest skipped {module}: {sorted(names - found)}")
