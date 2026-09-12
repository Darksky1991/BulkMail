import re
import unittest
from pathlib import Path

from lupa.lua51 import LuaRuntime


ROOT = Path(__file__).resolve().parents[1]


class MailFrameResolverTests(unittest.TestCase):
    def setUp(self):
        source = (ROOT / "BulkMail.lua").read_text(encoding="utf-8")
        match = re.search(
            r"(local tsmMailWasVisible = false.*?)(?=\r?\nfunction mod:OnEnable)",
            source,
            re.DOTALL,
        )
        self.assertIsNotNone(match, "getActiveMailFrame resolver is missing")

        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(
            """
            MailFrame = { name = "native" }
            tsmFrame = { name = "tsm" }
            MagicUtil = { getCalls = 0, resetCalls = 0 }

            function MagicUtil:ResetTSMFrameCache()
                self.resetCalls = self.resetCalls + 1
            end

            function MagicUtil:GetMailFrame()
                self.getCalls = self.getCalls + 1
                return tsmFrame, true
            end
            """
        )
        self.resolve = self.lua.execute(match.group(1) + "\nreturn getActiveMailFrame")

    def set_tsm_visible(self, visible):
        self.lua.globals().tsmVisible = visible
        self.lua.execute(
            """
            TSM_API = {
                IsUIVisible = function(uiName)
                    assert(uiName == "MAILING")
                    return tsmVisible
                end,
            }
            """
        )

    def test_native_mail_does_not_scan_frames(self):
        self.set_tsm_visible(False)

        frame, is_tsm = self.resolve()

        self.assertEqual(frame["name"], "native")
        self.assertFalse(is_tsm)
        self.assertEqual(self.lua.globals().MagicUtil["getCalls"], 0)
        self.assertEqual(self.lua.globals().MagicUtil["resetCalls"], 0)

    def test_entering_tsm_resets_once_then_reuses_discovery_state(self):
        self.set_tsm_visible(False)
        self.resolve()
        self.set_tsm_visible(True)

        first_frame, first_is_tsm = self.resolve()
        second_frame, second_is_tsm = self.resolve()

        self.assertEqual(first_frame["name"], "tsm")
        self.assertEqual(second_frame["name"], "tsm")
        self.assertTrue(first_is_tsm)
        self.assertTrue(second_is_tsm)
        self.assertEqual(self.lua.globals().MagicUtil["resetCalls"], 1)
        self.assertEqual(self.lua.globals().MagicUtil["getCalls"], 2)

    def test_returning_to_native_allows_a_later_tsm_rediscovery(self):
        self.set_tsm_visible(True)
        self.resolve()
        self.set_tsm_visible(False)

        native_frame, native_is_tsm = self.resolve()

        self.set_tsm_visible(True)
        tsm_frame, tsm_is_tsm = self.resolve()

        self.assertEqual(native_frame["name"], "native")
        self.assertFalse(native_is_tsm)
        self.assertEqual(tsm_frame["name"], "tsm")
        self.assertTrue(tsm_is_tsm)
        self.assertEqual(self.lua.globals().MagicUtil["resetCalls"], 2)
        self.assertEqual(self.lua.globals().MagicUtil["getCalls"], 2)


if __name__ == "__main__":
    unittest.main()
