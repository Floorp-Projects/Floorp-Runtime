# SPDX-License-Identifier: MPL-2.0

import re
import unittest
from pathlib import Path


class FloorpPreviewDispatchTests(unittest.TestCase):
    def test_private_call_pins_floorp_and_uses_read_permissions(self):
        workflow = (
            Path(__file__).resolve().parents[1] / "validate-runtime-source.yml"
        ).read_text(encoding="utf-8")
        preview = workflow.split("  floorp-starlight-preview:\n", 1)[1].split(
            "\n  resolve-build-context:", 1
        )[0]
        self.assertRegex(
            preview,
            r"uses: Floorp-Projects/Floorp/\.github/workflows/package\.yml@[a-f0-9]{40}\n",
        )
        self.assertIn("github.event_name == 'workflow_dispatch'", preview)
        self.assertIn("provenance_mode: experimental-v2-validation", preview)
        self.assertIn("skip_signing: true", preview)
        self.assertNotRegex(preview, r"\n\s+(?:environment|secrets):")
        self.assertRegex(
            preview, r"permissions:\n      actions: read\n      contents: read"
        )
        self.assertIsNotNone(
            re.search(
                r"resolve-build-context:\n    if: inputs\.floorp_preview_pin == ''",
                workflow,
            )
        )
