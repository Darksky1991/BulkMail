from pathlib import Path
import unittest

from lupa.lua51 import LuaRuntime, LuaSyntaxError


ROOT = Path(__file__).resolve().parents[1]


class LuaSyntaxTests(unittest.TestCase):
    def test_all_addon_lua_files_compile(self):
        lua = LuaRuntime(unpack_returned_tuples=True)
        sources = [ROOT / "BulkMail.lua", *sorted((ROOT / "Locales").glob("Locale-*.lua"))]
        for source in sources:
            with self.subTest(source=source.relative_to(ROOT)):
                try:
                    lua.compile(source.read_text(encoding="utf-8"), name=str(source))
                except LuaSyntaxError as error:
                    self.fail(str(error))
