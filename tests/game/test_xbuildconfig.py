import struct
import unittest
from pathlib import Path

from pgr_assets.game.xbuildconfig import (
    XBuildConfig,
    XBuildConfigError,
    parse_xbuildconfig,
)

FIXTURE = Path(__file__).parent / "fixtures" / "xbuildconfig_en_4.4.0.bin"
FIXTURE_490 = Path(__file__).parent / "fixtures" / "xbuildconfig_en_4.9.0.bin"


class ParseXBuildConfigTest(unittest.TestCase):
    def test_parses_known_fixture(self):
        config = parse_xbuildconfig(FIXTURE.read_bytes())
        self.assertIsInstance(config, XBuildConfig)
        self.assertEqual(config.key, "R0bYNv1p0RHLXEEe")
        self.assertEqual(config.bundle_id, "com.kurogame.punishing.grayraven.en")
        self.assertEqual(config.display_version, "4.4.0")
        self.assertEqual(config.internal_version, "4.4.0")
        self.assertEqual(config.build_number, "1774577433")
        self.assertEqual(config.build_model, "")

    def test_parses_490_layout_with_build_model(self):
        config = parse_xbuildconfig(FIXTURE_490.read_bytes())
        self.assertEqual(config.key, "clEoudH0zUSDQsQa")
        self.assertEqual(config.display_version, "4.9.0")
        self.assertEqual(config.internal_version, "4.9.1")
        self.assertEqual(config.build_number, "1792678635")
        self.assertEqual(config.build_model, "Release")

    def test_survives_fields_added_ahead_of_the_key(self):
        raw = FIXTURE_490.read_bytes()
        key_at = raw.index(b"clEoudH0zUSDQsQa") - 8
        extra = struct.pack("<i", 3) + b"New\0" + struct.pack("<i", 7)
        config = parse_xbuildconfig(raw[:key_at] + extra + raw[key_at:])
        self.assertEqual(config.key, "clEoudH0zUSDQsQa")
        self.assertEqual(config.build_model, "Release")

    def test_old_layout_does_not_depend_on_the_marker_value(self):
        raw = bytearray(FIXTURE.read_bytes())
        raw[128:132] = struct.pack("<i", 5)
        config = parse_xbuildconfig(bytes(raw))
        self.assertEqual(config.key, "R0bYNv1p0RHLXEEe")
        self.assertEqual(config.build_model, "")

    def test_rejects_config_without_a_key(self):
        raw = FIXTURE.read_bytes()
        with self.assertRaises(XBuildConfigError):
            parse_xbuildconfig(raw[:128])

    def test_rejects_wrong_name(self):
        raw = bytearray(FIXTURE.read_bytes())
        raw[32:44] = b"YBuildConfig"  # corrupt m_name (12-byte string at offset 32)
        with self.assertRaises(XBuildConfigError):
            parse_xbuildconfig(bytes(raw))

    def test_rejects_truncated(self):
        with self.assertRaises(XBuildConfigError):
            parse_xbuildconfig(b"\x00" * 8)


if __name__ == "__main__":
    unittest.main()
