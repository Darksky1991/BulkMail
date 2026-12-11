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

            BulkMail = {
                db = {
                    char = { isSink = false },
                    global = { bulkAddLimit = 0 },
                },
            }
            mod.db = BulkMail.db
            destCache = {}
            cacheLock = false
            numItems = 0
            updateCalls = 0
            canSendCalls = 0
            rulesDestCalls = 0
            ruleDestByItem = {}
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
            function rulesCacheDest(item)
                rulesDestCalls = rulesDestCalls + 1
                return ruleDestByItem[item]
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
        chunk = extract("local userExcluded = {}", "-- Organize the send queue")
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

    def test_bulk_add_limit_caps_new_bag_slots(self):
        lua, api = self.new_queue_runtime()
        lua.globals().BulkMail["db"]["global"]["bulkAddLimit"] = 2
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

        self.assertEqual(lua.globals().numItems, 2)

    def test_bulk_remove_ignores_add_limit(self):
        lua, api = self.new_queue_runtime()
        lua.globals().BulkMail["db"]["global"]["bulkAddLimit"] = 1
        lua.execute(
            """
            bagItems = {
                { 0, 1, 1001 },
                { 0, 2, 1001 },
                { 0, 3, 1001 },
            }
            """
        )
        for slot in range(1, 4):
            api["add"](0, slot, True)

        api["bulkToggle"](0, 1, 1001)

        self.assertEqual(lua.globals().numItems, 0)

    def test_rule_lookup_is_reused_for_matching_item_ids(self):
        lua, api = self.new_queue_runtime()
        lua.execute(
            """
            destCache = { Recipient = true }
            ruleDestByItem = { [1001] = "Recipient" }
            bagItems = {
                { 0, 1, 1001 },
                { 0, 2, 1001 },
                { 0, 3, 1001 },
            }
            """
        )

        api["build"]("Recipient")

        self.assertEqual(lua.globals().rulesDestCalls, 1)
        self.assertEqual(lua.globals().numItems, 3)

    def test_switching_recipient_removes_auto_items_without_rechecking_queue_rules(self):
        lua, api = self.new_queue_runtime()
        lua.execute(
            """
            destCache = { Recipient = true }
            ruleDestByItem = { [2002] = "Recipient" }
            bagItems = {
                { 0, 1, 1001 },
                { 0, 2, 2002 },
            }
            """
        )
        api["add"](0, 1, True)
        api["build"]("Recipient")
        lua.globals().rulesDestCalls = 0
        lua.globals().destCache = lua.table()

        api["build"]("Other")

        self.assertEqual(lua.globals().rulesDestCalls, 0)
        self.assertEqual(lua.globals().numItems, 1)


class RecipientAndSendingTests(unittest.TestCase):
    def new_recipient_runtime(self, autocomplete_result=False):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            buildCalls = 0
            sendDest = ""
            autocompleteResult = false
            SEND_QUEUE_CONTROLS_HEIGHT = 166
            SEND_QUEUE_MIN_WIDTH = 330
            UIParent = {}
            TooltipBackdropTemplateMixin = nil
            BackdropTemplateMixin = nil
            AUTOCOMPLETE_LIST = { MAIL = { include = {}, exclude = {} } }
            GetAutoCompleteResults = function() end
            L = setmetatable({}, { __index = function(_, key) return key end })
            GameTooltip = {}
            GameFontNormal = {}
            GameFontDisable = {}
            GameFontHighlight = {}
            SendMailNameEditBox = { text = "" }
            SendMailMailButton = { IsEnabled = function() return true end }
            function SendMailNameEditBox:SetText(text) self.text = text end
            function SendMailNameEditBox:GetText() return self.text end
            function sendCacheBuild() buildCalls = buildCalls + 1 end
            function AutoCompleteEditBox_SetAutoCompleteSource() end
            function AutoCompleteEditBox_OnTextChanged() end
            function AutoCompleteEditBox_OnTabPressed() end
            function AutoCompleteEditBox_OnEditFocusLost() end
            function AutoCompleteEditBox_OnEscapePressed() return false end
            function AutoCompleteEditBox_OnEnterPressed(editBox)
                if autocompleteResult then
                    editBox.text = "Completed"
                end
                return autocompleteResult
            end

            local noop = function() end
            local fontString = setmetatable({}, {
                __index = function() return noop end,
            })
            local frameMethods = {
                SetHeight = noop,
                SetWidth = noop,
                SetSize = noop,
                SetPoint = noop,
                SetAutoFocus = noop,
                SetParent = noop,
                Show = noop,
                EnableMouse = noop,
                ClearAllPoints = noop,
                SetFrameStrata = noop,
                SetClampedToScreen = noop,
                SetMovable = noop,
                RegisterForDrag = noop,
                StopMovingOrSizing = noop,
                GetPoint = function() return "TOPLEFT", nil, "TOPLEFT", 0, 0 end,
                SetNormalFontObject = noop,
                SetDisabledFontObject = noop,
                SetHighlightFontObject = noop,
                SetEnabled = noop,
                SetChecked = noop,
                SetNumeric = noop,
                SetMaxLetters = noop,
                SetScript = function(self, name, callback)
                    self.scripts[name] = callback
                end,
                CreateFontString = function() return fontString end,
                CreateTexture = function() return fontString end,
                GetText = function(self) return self.text or "" end,
                SetText = function(self, text) self.text = text end,
                HasFocus = function() return true end,
                ClearFocus = noop,
            }
            function CreateFrame(frameType)
                local frame = { scripts = {}, text = "" }
                for name, method in pairs(frameMethods) do frame[name] = method end
                if frameType == "CheckButton" then frame.Text = fontString end
                return frame
            end
            mod = { db = { global = { bulkAddLimit = 0 }, profile = {} } }
            function mod:ApplyRecipientAutoComplete() end
            """
        )
        lua.globals().autocompleteResult = autocomplete_result
        creator = lua.execute(
            extract(
                "local function commitRecipient",
                "function mod:ShowSendQueueGUI",
            )
            + "\nreturn _createOrAttachRecipientBar"
        )
        creator(lua.table())
        return lua, lua.globals().mod["_recipientBar"]["editBox"]

    def test_typing_in_addon_recipient_does_not_rebuild_queue(self):
        lua, edit_box = self.new_recipient_runtime()
        edit_box["text"] = "Rec"

        edit_box["scripts"]["OnTextChanged"](edit_box, True)

        self.assertEqual(lua.globals().buildCalls, 0)
        self.assertEqual(lua.globals().SendMailNameEditBox["text"], "")

    def test_enter_commits_autocomplete_result_once(self):
        lua, edit_box = self.new_recipient_runtime(autocomplete_result=True)
        edit_box["text"] = "Rec"

        edit_box["scripts"]["OnEnterPressed"](edit_box)

        self.assertEqual(lua.globals().sendDest, "Completed")
        self.assertEqual(lua.globals().SendMailNameEditBox["text"], "Completed")
        self.assertEqual(lua.globals().buildCalls, 1)

    def test_send_click_does_not_commit_or_send_an_unconfirmed_recipient(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            frame = {}
            sendCache = { [0] = { [1] = true } }
            sendDest = "OldRecipient"
            cacheLock = false
            numItems = 1
            buildCalls = 0
            organizeCalls = 0
            sendCalls = 0
            originalCalls = 0

            SendMailNameEditBox = { text = "OldRecipient" }
            function SendMailNameEditBox:GetText() return self.text end
            function SendMailNameEditBox:SetText(text) self.text = text end
            SendMailCODButton = { GetChecked = function() return false end }
            SendMailMoney = {}
            SendMailSendMoneyButton = { GetChecked = function() return false end }
            SendMailSubjectEditBox = { GetText = function() return "" end }
            function MoneyInputFrame_GetCopper() return 0 end
            function GetSendMailItem() return nil end
            function sendCacheBuild() buildCalls = buildCalls + 1 end
            function organizeSendCache() organizeCalls = organizeCalls + 1 end

            mod = {
                db = { char = {} },
                hooks = {},
                _recipientBar = {
                    IsShown = function() return true end,
                    editBox = {
                        focusCalls = 0,
                        GetText = function() return "NewRecipient" end,
                        SetFocus = function(self) self.focusCalls = self.focusCalls + 1 end,
                    },
                },
            }
            function mod:UpdateSendQueueStatus() end
            function mod:Send()
                sendCalls = sendCalls + 1
            end
            mod.hooks[frame] = {
                OnClick = function()
                    originalCalls = originalCalls + 1
                end,
            }
            """
        )
        lua.execute(
            extract(
                "function mod:SendMailMailButton_OnClick",
                "function mod:MailFrameTab1_OnClick",
            )
        )

        lua.globals().mod.SendMailMailButton_OnClick(lua.globals().mod, lua.globals().frame, None)

        self.assertEqual(lua.globals().SendMailNameEditBox["text"], "OldRecipient")
        self.assertEqual(lua.globals().sendDest, "OldRecipient")
        self.assertEqual(lua.globals().buildCalls, 0)
        self.assertEqual(lua.globals().sendCalls, 0)
        self.assertEqual(lua.globals().organizeCalls, 0)
        self.assertEqual(lua.globals().originalCalls, 0)
        self.assertFalse(lua.globals().cacheLock)
        self.assertEqual(lua.globals().mod["_recipientBar"]["editBox"]["focusCalls"], 1)

    def test_hidden_recipient_bar_does_not_block_native_send(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            sendCache = { [0] = { [1] = true } }
            destSendCache = {}
            sendDest = "NativeRecipient"
            cacheLock = false
            numItems = 1

            SendMailNameEditBox = { text = "NativeRecipient" }
            SendMailMailButton = {}
            SendMailSubjectEditBox = { GetText = function() return "" end }
            function SendMailNameEditBox:GetText() return self.text end
            SendMailCODButton = { GetChecked = function() return false end }
            SendMailMoney = {}
            function MoneyInputFrame_GetCopper() return 0 end
            function firstSendMailItemSlot() return nil end
            function organizeSendCache()
                destSendCache = { NativeRecipient = { { 0, 1 } } }
            end

            mod = {
                db = { char = {}, profile = { blizzardSendsQueue = true } },
                _recipientBar = {
                    IsShown = function() return false end,
                    editBox = {
                        focusCalls = 0,
                        GetText = function() return "StaleHiddenRecipient" end,
                        SetFocus = function(self) self.focusCalls = self.focusCalls + 1 end,
                    },
                },
                sendCalls = 0,
            }
            function mod:UpdateSendQueueStatus() end
            function mod:Send() self.sendCalls = self.sendCalls + 1 end
            """
        )
        lua.execute(
            extract(
                "function mod:SendMailMailButton_OnClick",
                "function mod:MailFrameTab1_OnClick",
            )
        )

        lua.globals().mod.SendMailMailButton_OnClick(lua.globals().mod, lua.globals().SendMailMailButton, None)

        self.assertEqual(lua.globals().mod["sendCalls"], 1)
        self.assertEqual(lua.globals().mod["_recipientBar"]["editBox"]["focusCalls"], 0)

    def test_send_progress_counts_only_items_with_a_destination(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            sendCache = { [0] = { [1] = true, [2] = true } }
            destSendCache = {}
            sendDest = ""
            cacheLock = false
            numItems = 2

            SendMailNameEditBox = { text = "" }
            SendMailMailButton = {}
            SendMailSubjectEditBox = { GetText = function() return "" end }
            function SendMailNameEditBox:GetText() return self.text end
            function SendMailNameEditBox:SetText(text) self.text = text end
            SendMailCODButton = { GetChecked = function() return false end }
            SendMailMoney = {}
            function MoneyInputFrame_GetCopper() return 0 end
            function firstSendMailItemSlot() return nil end
            function organizeSendCache()
                destSendCache = { Recipient = { { 0, 1 } } }
            end

            mod = {
                db = { char = {} },
                _recipientBar = {
                    IsShown = function() return true end,
                    editBox = { GetText = function() return "" end },
                },
                sendCalls = 0,
            }
            function mod:UpdateSendQueueStatus() end
            function mod:Send() self.sendCalls = self.sendCalls + 1 end
            """
        )
        lua.execute(
            extract(
                "function mod:SendMailMailButton_OnClick",
                "function mod:MailFrameTab1_OnClick",
            )
        )

        lua.globals().mod.SendMailMailButton_OnClick(lua.globals().mod, None, None)

        self.assertEqual(lua.globals().mod["_sendTotal"], 1)
        self.assertEqual(lua.globals().mod["_sendRemaining"], 1)
        self.assertEqual(lua.globals().mod["sendCalls"], 1)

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
        self.assertEqual(lua.globals().originalCalls, 0)

    def test_mail_success_waits_for_attachment_slots_without_rebuilding_queue(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            mod = {
                _sendingBulk = true,
                _sendRemaining = 5,
                _pendingSendCount = 2,
                refreshCalls = 0,
                scheduleCalls = 0,
                statusCalls = 0,
                sendCalls = 0,
            }
            occupied = true
            function firstSendMailItemSlot() return occupied and 1 or nil end
            function mod:RefreshSendQueueGUI()
                self.refreshCalls = self.refreshCalls + 1
            end
            function mod:UpdateSendQueueStatus()
                self.statusCalls = self.statusCalls + 1
            end
            function mod:ScheduleTimer(name, delay, cod)
                assert(name == "ContinueBulkSend")
                assert(delay == 0.1)
                self.scheduleCalls = self.scheduleCalls + 1
            end
            function mod:Send()
                self.sendCalls = self.sendCalls + 1
            end
            """
        )
        lua.execute(extract("local SLOT_CLEAR_DELAY", "function mod:SECURE_TRANSFER_CANCEL"))

        lua.globals().mod.MAIL_SEND_SUCCESS(lua.globals().mod)

        self.assertEqual(lua.globals().mod["refreshCalls"], 0)
        self.assertEqual(lua.globals().mod["scheduleCalls"], 1)
        self.assertEqual(lua.globals().mod["statusCalls"], 1)
        self.assertEqual(lua.globals().mod["_sendRemaining"], 3)
        self.assertEqual(lua.globals().mod["_pendingSendCount"], 0)

        lua.execute("mod:ContinueBulkSend()")
        self.assertEqual(lua.globals().mod["sendCalls"], 0)
        self.assertEqual(lua.globals().mod["scheduleCalls"], 2)
        lua.execute("occupied = false; mod:ContinueBulkSend()")
        self.assertEqual(lua.globals().mod["sendCalls"], 1)


class QueueWindowLayoutTests(unittest.TestCase):
    def new_queue_window_runtime(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(
            """
            SEND_QUEUE_CONTROLS_HEIGHT = 166
            SEND_QUEUE_GAP = 4
            SEND_QUEUE_MIN_WIDTH = 330
            L = setmetatable({}, { __index = function(_, key) return key end })
            sendCache = {}
            sendDest = ""
            numItems = 0
            UIParent = { GetHeight = function() return 1000 end }
            MailFrame = {}
            BulkMailInbox = nil
            SendMailMailButton = { IsEnabled = function() return false end }
            local mailFrame = { GetHeight = function() return 500 end }
            function getActiveMailFrame() return mailFrame, false end
            function color(text) return text end
            function _addIndentedCell(tooltip, text)
                return tooltip:AddLine(text)
            end

            local noop = function() end
            tooltip = { lines = 0 }
            function tooltip:EnableMouse() end
            function tooltip:SetScript() end
            function tooltip:RegisterForDrag() end
            function tooltip:SetMovable() end
            function tooltip:SetColumnLayout() end
            function tooltip:Clear() end
            function tooltip:ClearAllPoints() end
            function tooltip:SetPoint(point, relativeTo, relativePoint)
                self.point = { point, relativeTo, relativePoint }
            end
            function tooltip:AddHeader() self.lines = self.lines + 1 return self.lines end
            function tooltip:AddLine() self.lines = self.lines + 1 return self.lines end
            function tooltip:SetCell() end
            function tooltip:SetLineScript() end
            function tooltip:GetFont() return {} end
            function tooltip:SetFrameStrata() end
            function tooltip:SetClampedToScreen() end
            function tooltip:Show() end
            function tooltip:GetTop() return 500 end
            function tooltip:GetScale() return 1 end
            function tooltip:GetWidth() return 330 end
            function tooltip:SetWidth(width) self.width = width end
            function tooltip:UpdateScrolling(height) self.scrollHeight = height end
            function tooltip:SetHeight(height) self.height = height end
            tooltip.StartMoving = noop
            tooltip.StopMovingOrSizing = noop

            QTIP = { Acquire = function() return tooltip end }
            mod = { db = { profile = { freePosition = false } } }
            function mod:UpdateSendQueueStatus() end
            BulkMail = mod
            function BulkMail:HideSendQueueGUI() end
            controlPanel = {
                id = "controls",
                GetHeight = function() return SEND_QUEUE_CONTROLS_HEIGHT end,
                SetWidth = noop,
                ClearAllPoints = noop,
                SetPoint = noop,
                Show = noop,
            }
            function _createOrAttachRecipientBar()
                mod._recipientBar = controlPanel
                return controlPanel
            end
            """
        )
        lua.execute(
            extract(
                "function mod:ShowSendQueueGUI",
                "--[[----------------------------------------------------------------------------\nStaticPopups",
            )
        )
        return lua

    def test_item_list_uses_mailbox_height_below_fixed_controls(self):
        lua = self.new_queue_window_runtime()

        lua.globals().mod.ShowSendQueueGUI(lua.globals().mod)

        tooltip = lua.globals().tooltip
        self.assertEqual(tooltip["scrollHeight"], 330)
        self.assertEqual(tooltip["height"], 330)
        self.assertEqual(tooltip["point"][2]["id"], "controls")
        self.assertEqual(tooltip["point"][3], "BOTTOMLEFT")

    def test_queue_render_reuses_rule_lookup_for_matching_item_ids(self):
        lua = self.new_queue_window_runtime()
        lua.execute(
            """
            sendCache = { [0] = { [1] = true, [2] = true, [3] = true } }
            numItems = 3
            ruleDestCalls = 0
            mod.db.char = {}
            fmt = string.format
            strlen = string.len
            function linkToId(item) return item end
            function GetContainerItemLink() return 1001 end
            C_Container = {
                GetContainerItemInfo = function()
                    return { itemName = "Item", iconFileID = 1, stackCount = 1 }
                end,
            }
            function rulesCacheDest()
                ruleDestCalls = ruleDestCalls + 1
                return "Recipient"
            end
            """
        )

        lua.globals().mod.ShowSendQueueGUI(lua.globals().mod)

        self.assertEqual(lua.globals().ruleDestCalls, 1)


if __name__ == "__main__":
    unittest.main()
