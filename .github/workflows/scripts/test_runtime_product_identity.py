# SPDX-License-Identifier: MPL-2.0

import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime_product_identity import configure_validation_product
from verify_runtime_product import verify_native_product


class ProductIdentityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.branding_root = self.root / "browser/branding"
        self.source_branding = Path(__file__).resolve().parents[2] / "assets/branding"
        for name in ("floorp-official", "floorp-daylight"):
            folder = self.branding_root / name
            folder.mkdir(parents=True)
            (folder / "configure.sh").write_bytes(
                (self.source_branding / name / "configure.sh").read_bytes()
            )
            (folder / "brand.ftl").write_text("-brand-short-name = Floorp\n")
        self.mozconfig = self.root / "mozconfig"
        self.original = "ac_add_options --enable-update-channel=release\nac_add_options --enable-optimize\n"
        self.mozconfig.write_text(self.original)

    def test_validation_products_use_correct_train_and_unique_native_identity(self):
        for flavor, source, default_channel, profile, remoting, mac_id in (
            ("stable", "release", "release", "Floorp", "floorp", "Floorp"),
            (
                "daylight",
                "beta",
                "daylight",
                "Floorp-Daylight",
                "floorp-daylight",
                "FloorpDaylight",
            ),
            (
                "starlight",
                "release",
                "starlight",
                "Floorp-Starlight",
                "floorp-starlight",
                "FloorpStarlight",
            ),
        ):
            with self.subTest(flavor=flavor):
                self.mozconfig.write_text(self.original)
                selected = configure_validation_product(
                    self.mozconfig, self.branding_root, flavor, f"refs/heads/{source}"
                )
                config = self.mozconfig.read_text()
                brand = selected.joinpath("configure.sh").read_text()
                self.assertEqual(config.count("--enable-update-channel="), 1)
                self.assertIn(f"--enable-update-channel={default_channel}\n", config)
                self.assertIn("--enable-optimize\n", config)
                if flavor != "stable":
                    self.assertIn(
                        f"export FLOORP_RUNTIME_APP_PROFILE={profile}\n", config
                    )
                    self.assertIn(f'MOZ_APP_REMOTINGNAME="{remoting}"\n', brand)
                    self.assertIn(f'MOZ_MACBUNDLE_ID="{mac_id}"\n', brand)
                    assignments = re.findall(r"^(MOZ_\w+)=", brand, re.MULTILINE)
                    self.assertEqual(len(assignments), len(set(assignments)))
        self.assertEqual(
            self.branding_root.joinpath("floorp-official/configure.sh").read_bytes(),
            self.source_branding.joinpath("floorp-official/configure.sh").read_bytes(),
        )

    def test_wrong_train_or_unknown_flavor_leaves_config_untouched(self):
        for flavor, ref in (
            ("daylight", "refs/heads/release"),
            ("stable", "refs/heads/beta"),
            ("beta", "refs/heads/release"),
            ("starlight", "refs/heads/main"),
        ):
            with self.subTest(flavor=flavor, ref=ref), self.assertRaises(ValueError):
                configure_validation_product(
                    self.mozconfig, self.branding_root, flavor, ref
                )
        self.assertEqual(self.mozconfig.read_text(), self.original)

    def test_probe_uses_compiled_channel_and_ini_identity(self):
        ini = """[App]
BuildID=20261208175451
Name=Floorp
Vendor=Ablaze
Profile=Floorp-Starlight
RemotingName=floorp-starlight
"""
        native = 'FLOORP_NATIVE_CHANNEL ["starlight","starlight"]\n'
        verify_native_product(native, ini, "starlight", "20261208175451")
        for invalid, wrong_ini in (
            (native.replace('"starlight"', '"default"'), ini),
            (native + native, ini),
            (native, ini.replace("floorp-starlight", "floorp")),
            (native, ini.replace("20261208175451", "20261208175452")),
        ):
            with self.subTest(native=invalid, ini=wrong_ini), self.assertRaises(
                ValueError
            ):
                verify_native_product(invalid, wrong_ini, "starlight", "20261208175451")


if __name__ == "__main__":
    unittest.main()
