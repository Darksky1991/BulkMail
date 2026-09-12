import unittest
from pathlib import Path

from lupa.lua51 import LuaRuntime


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "BulkMail.lua").read_text(encoding="utf-8")


def extract(start, end):
    start_index = SOURCE.index(start)
    end_index = SOURCE.index(end, start_index)
    return SOURCE[start_index:end_index]


class QueueBatchingTests(unittest.TestCase):
    def new_queue_runtime(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            mod = { refreshCalls = 0, printCalls = 0 }
            function mod:RefreshSendQueueGUI()
                self.refreshCalls = self.refreshCalls + 1
            end
            function mod:Print()
                self.printCalls = self.printCalls + 1
            end

            BulkMail = { db = { char = { isSink = false } } }
            destCache = {}
            cacheLock = false
            numItems = 0
            updateCalls = 0
            canSendCalls = 0
            rulesDestCalls = 0
            bagItems = {}
            fmt = string.format
            L = setmetatable({}, { __index = function(_, key) return key end })

            function new() return {} end
            function del() return nil end
            function linkToId(item) return item end
            function GetContainerItemInfo() return true end
            function GetContainerItemLink(bag, slot) return bagItems[slot] and bagItems[slot][3] end
            function isItemMailable() return true end
            function shadeBagSlot() end
            function updateSendCost() updateCalls = updateCalls + 1 end
            function SendMailFrame_CanSend() canSendCalls = canSendCalls + 1 end
            function rulesCacheDest()
                rulesDestCalls = rulesDestCalls + 1
                return nil
            end
            function bagIter()
                local index = 0
                return function()
                    index = index + 1
                    local item = bagItems[index]
                    if item then return item[1], item[2], item[3] end
                end
            end
            """
        )
        chunk = extract("sendCache = {}", "-- Organize the send queue")
        api = lua.execute(
            chunk
            + """
            return {
                add = sendCacheAdd,
                bulkToggle = bulkToggleBagItem,
                build = sendCacheBuild,
            }
            """
        )
        return lua, api

    def test_bulk_add_updates_expensive_ui_once(self):
        lua, api = self.new_queue_runtime()
        lua.execute(
            """
            bagItems = {
                { 0, 1, 1001 },
                { 0, 2, 1001 },
                { 0, 3, 1001 },
            }
            """
        )

        api["bulkToggle"](0, 1, 1001)

        self.assertEqual(lua.globals().mod["refreshCalls"], 1)
        self.assertEqual(lua.globals().canSendCalls, 1)
        self.assertEqual(lua.globals().updateCalls, 0)

    def test_cache_build_refreshes_once_after_cleanup(self):
        lua, api = self.new_queue_runtime()
        lua.execute(
            """
            bagItems = {
                { 0, 1, 1001 },
                { 0, 2, 1002 },
                { 0, 3, 1003 },
            }
            """
        )
        for slot in range(1, 4):
            api["add"](0, slot, True)
        lua.globals().mod["refreshCalls"] = 0
        lua.globals().canSendCalls = 0
        lua.globals().updateCalls = 0

        api["build"]("recipient-without-rules")

        self.assertEqual(lua.globals().mod["refreshCalls"], 1)
        self.assertEqual(lua.globals().canSendCalls, 1)
        self.assertEqual(lua.globals().updateCalls, 0)

    def test_cache_lock_suppresses_queue_rebuild(self):
        lua, api = self.new_queue_runtime()
        lua.globals().cacheLock = True

        api["build"]("recipient")

        self.assertEqual(lua.globals().mod["refreshCalls"], 0)
        self.assertEqual(lua.globals().canSendCalls, 0)


class RecipientAndSendingTests(unittest.TestCase):
    def test_programmatic_recipient_sync_does_not_rebuild_queue(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            frame = {}
            cacheLock = false
            sendDest = ""
            buildCalls = 0
            originalCalls = 0
            function sendCacheBuild() buildCalls = buildCalls + 1 end
            SendMailNameEditBox = { GetText = function() return "Recipient" end }
            mod = {
                _updatingRecipient = true,
                hooks = {},
            }
            mod.hooks[frame] = {
                OnTextChanged = function()
                    originalCalls = originalCalls + 1
                end,
            }
            """
        )
        lua.execute(
            extract(
                "function mod:SendMailNameEditBox_OnTextChanged",
                "--[[----------------------------------------------------------------------------\nPublic Functions",
            )
        )

        lua.globals().mod.SendMailNameEditBox_OnTextChanged(lua.globals().mod, lua.globals().frame, None)

        self.assertEqual(lua.globals().buildCalls, 0)
        self.assertEqual(lua.globals().originalCalls, 1)

    def test_mail_success_schedules_next_send_without_rebuilding_queue(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            mod = { _sendingBulk = true, refreshCalls = 0, scheduleCalls = 0 }
            function mod:RefreshSendQueueGUI()
                self.refreshCalls = self.refreshCalls + 1
            end
            function mod:ScheduleTimer(name, delay, cod)
                assert(name == "Send")
                assert(delay == 0.1)
                self.scheduleCalls = self.scheduleCalls + 1
            end
            """
        )
        lua.execute(extract("function mod:MAIL_SEND_SUCCESS", "function mod:SECURE_TRANSFER_CANCEL"))

        lua.globals().mod.MAIL_SEND_SUCCESS(lua.globals().mod)

        self.assertEqual(lua.globals().mod["refreshCalls"], 0)
        self.assertEqual(lua.globals().mod["scheduleCalls"], 1)


if __name__ == "__main__":
    unittest.main()
