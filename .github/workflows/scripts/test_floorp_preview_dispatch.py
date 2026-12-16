# SPDX-License-Identifier: MPL-2.0

import re
import unittest
from pathlib import Path


class FloorpPreviewDispatchTests(unittest.TestCase):
    def test_unsigned_preview_call_pins_floorp_and_uses_read_permissions(self):
        workflow = (
            Path(__file__).resolve().parents[1] / "validate-runtime-source.yml"
        ).read_text(encoding="utf-8")
        preview = workflow.split("  floorp-starlight-preview:\n", 1)[1].split(
            "\n  resolve-build-context:", 1
        )[0]
        reference = re.search(
            r"uses: Floorp-Projects/Floorp/\.github/workflows/package\.yml@([a-f0-9]{40})\n",
            preview,
        )
        self.assertIsNotNone(reference)
        self.assertIn(f"floorp_head_sha: {reference.group(1)}\n", preview)
        self.assertIn("github.event_name == 'workflow_dispatch'", preview)
        self.assertIn("inputs.floorp_preview_pin != ''", preview)
        self.assertIn("inputs.validation_target == 'linux-x86_64'", preview)
        self.assertIn("inputs.validation_flavor == ''", preview)
        self.assertIn("inputs.requested_MOZ_BUILD_DATE == ''", preview)
        self.assertIn("platform: Linux-x64", preview)
        self.assertIn(
            "experimental_candidate_pin: ${{ inputs.floorp_preview_pin }}", preview
        )
        self.assertIn("public Actions artifacts", workflow)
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

    def test_mixed_preview_and_runtime_inputs_fail_explicitly(self):
        text = (
            Path(__file__).resolve().parents[1] / "validate-runtime-source.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("  reject-mixed-preview-inputs:", text)
        reject = text.split("  reject-mixed-preview-inputs:", 1)[1].split(
            "  floorp-starlight-preview:", 1
        )[0]
        for required in (
            "inputs.floorp_preview_pin != ''",
            "inputs.validation_target != 'linux-x86_64'",
            "inputs.validation_flavor != ''",
            "inputs.requested_MOZ_BUILD_DATE != ''",
            "permissions: {}",
            "exit 1",
        ):
            self.assertIn(required, reject)
