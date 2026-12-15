"""The program entry point loads and knows its start options."""

from __future__ import annotations

import unittest


class EntryTests(unittest.TestCase):
    def test_entry_point_loads(self) -> None:
        import airman_app  # noqa: F401 - a syntax error anywhere on the start path fails here
        from airman import tray  # noqa: F401
        from airman.__main__ import _parse_args

        self.assertTrue(_parse_args(["--headless"]).headless)
        self.assertTrue(_parse_args(["--tray"]).tray)


if __name__ == "__main__":
    unittest.main()
