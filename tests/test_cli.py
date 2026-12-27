"""The command line surface, including the exit codes other tools would rely on."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from nutrilabel.cli import main

ROOT = Path(__file__).resolve().parent.parent
LABELS = ROOT / "fixtures" / "labels"
OCR = ROOT / "fixtures" / "ocr"


def run(argv) -> tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = main([str(part) for part in argv])
    return code, buffer.getvalue()


class TestExitCodes(unittest.TestCase):
    def test_check_on_a_correct_label_exits_zero(self):
        code, _ = run(["check", LABELS / "fda-sample-panel.json"])
        self.assertEqual(code, 0)

    def test_check_on_a_broken_label_exits_one(self):
        code, output = run(["check", LABELS / "broken-energy-mismatch.json"])
        self.assertEqual(code, 1)
        self.assertIn("INCONSISTENT", output)

    def test_check_over_a_mixed_set_exits_one(self):
        code, _ = run(["check", LABELS / "fda-sample-panel.json",
                       LABELS / "broken-mass-budget.json"])
        self.assertEqual(code, 1)

    def test_ocr_exits_one_when_a_row_was_refused(self):
        code, output = run(["ocr", OCR / "smudged-panel.tsv"])
        self.assertEqual(code, 1)
        self.assertIn("REFUSED", output)

    def test_ocr_exits_zero_on_a_clean_read(self):
        code, _ = run(["ocr", OCR / "clean-panel.tsv"])
        self.assertEqual(code, 0)

    def test_a_broken_label_file_exits_two_rather_than_crashing(self):
        code, output = run(["normalize", LABELS / "does-not-exist.json"])
        self.assertEqual(code, 2)
        self.assertIn("cannot read", output)


class TestOutputAlwaysStatesTheBasis(unittest.TestCase):
    def test_normalize_prints_the_basis_banner(self):
        for basis in ("per_serving", "per_100g", "per_100kcal", "per_container"):
            code, output = run(["normalize", LABELS / "fda-sample-panel.json", "--basis", basis])
            self.assertEqual(code, 0)
            self.assertIn("BASIS IN FORCE:", output)

    def test_compare_prints_the_basis_banner(self):
        code, output = run(["compare", LABELS / "cereal-a-flakes.json",
                            LABELS / "cereal-b-granola.json", "--basis", "per_100g"])
        self.assertEqual(code, 0)
        self.assertIn("BASIS IN FORCE:", output)
        self.assertIn("per 100 g", output)

    def test_json_output_carries_the_basis_on_every_value(self):
        code, output = run(["normalize", LABELS / "fda-sample-panel.json",
                            "--basis", "per_container", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(output)
        self.assertEqual(payload["basis"], "per_container")
        for key, value in payload["values"].items():
            self.assertEqual(value["basis"], "per_container", key)
            self.assertIn("citation", value)


class TestEveryViewStatesItsBasis(unittest.TestCase):
    """A figure with no basis printed beside it is the mistake the tool exists to stop.

    Both renderers, all four bases. The basis has to appear before any number, which is
    why the assertion is on the position of the marker rather than only its presence.
    """

    BASES = ("per_serving", "per_100g", "per_100kcal", "per_container")

    def test_normalize_names_the_basis_before_any_figure(self):
        for basis in self.BASES:
            with self.subTest(basis=basis):
                code, output = run(["normalize", LABELS / "fda-sample-panel.json",
                                    "--basis", basis])
                self.assertEqual(code, 0)
                # The table header, not a nutrient key: per_100kcal omits the energy row
                # on purpose, because 100 kcal per 100 kcal is not information.
                self.assertLess(output.index("BASIS IN FORCE"), output.index("nutrient"))

    def test_compare_names_the_basis_before_any_figure(self):
        for basis in self.BASES:
            with self.subTest(basis=basis):
                code, output = run(["compare", LABELS / "cereal-a-flakes.json",
                                    LABELS / "cereal-b-granola.json", "--basis", basis])
                self.assertEqual(code, 0)
                self.assertLess(output.index("BASIS IN FORCE"), output.index("nutrient"))

    def test_compare_refuses_a_mix_of_mass_and_volume_per_hundred(self):
        for extra in ([], ["--json"]):
            with self.subTest(extra=extra):
                code, output = run(["compare", LABELS / "cereal-a-flakes.json",
                                    LABELS / "us-whole-milk.json", "--basis", "per_100g",
                                    *extra])
                self.assertEqual(code, 2)
                self.assertIn("cannot compare per 100 g with per 100 ml", output)
                self.assertIn("--basis per_100kcal", output)
                self.assertNotIn("ratios between", output)

    def test_compare_accepts_two_volume_labels_per_hundred(self):
        code, output = run(["compare", LABELS / "us-whole-milk.json",
                            LABELS / "us-diet-soda.json", "--basis", "per_100g"])
        self.assertEqual(code, 0)
        self.assertIn("per 100 ml", output)
        self.assertIn("ratios between", output)

    def test_compare_allows_mixed_media_on_an_energy_basis(self):
        code, output = run(["compare", LABELS / "cereal-a-flakes.json",
                            LABELS / "us-whole-milk.json", "--basis", "per_100kcal",
                            "--json"])
        self.assertEqual(code, 0)
        self.assertEqual([row["basis"] for row in json.loads(output)], ["per_100kcal"] * 2)

    def test_compare_carries_the_compounding_warning_through(self):
        """compare was dropping the per-label warnings that normalize prints.

        Per container is the basis where the warning matters most, and comparing two
        products is the moment a reader is most likely to take the numbers at face value.
        Found by verify.sh, which looked for the warning in compare's output and did not
        find it.
        """
        code, output = run(["compare", LABELS / "cereal-a-flakes.json",
                            LABELS / "cereal-b-granola.json", "--basis", "per_container"])
        self.assertEqual(code, 0)
        self.assertIn("compounds two roundings", output)
        # And it must not appear on a basis where no compounding happens.
        _, per_serving = run(["compare", LABELS / "cereal-a-flakes.json",
                              LABELS / "cereal-b-granola.json", "--basis", "per_serving"])
        self.assertNotIn("compounds two roundings", per_serving)


class TestDeclaredHundredBasis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.panel = Path(self.tmp.name) / "volume.json"
        self.write_panel()

    def write_panel(self, **extra):
        self.panel.write_text(json.dumps({
            "name": "Synthetic volume panel",
            "format": "EU_1169",
            "declared_basis": "per_100ml",
            "nutrients": {"energy_kcal": 40, "protein": 3},
            **extra,
        }), encoding="utf-8")

    def test_volume_basis_without_serving_or_net_is_preserved(self):
        code, output = run(["normalize", self.panel, "--basis", "per_100g", "--json"])
        self.assertEqual(code, 0)
        label = json.loads(output)
        self.assertEqual(label["basis_label"], "per 100 ml")
        self.assertEqual(label["values"]["energy_kcal"]["lo_exact"], "79/2")

    def test_volume_basis_without_quantity_compares_with_volume_not_mass(self):
        for extra in ([], ["--json"]):
            with self.subTest(extra=extra):
                code, output = run(["compare", self.panel,
                                    LABELS / "cereal-a-flakes.json", *extra])
                self.assertEqual(code, 2)
                self.assertIn("without a density conversion", output)
                code, output = run(["compare", self.panel,
                                    LABELS / "us-whole-milk.json", *extra])
                self.assertEqual(code, 0)
                if extra:
                    self.assertEqual([row["basis_label"] for row in json.loads(output)],
                                     ["per 100 ml", "per 100 ml"])
                else:
                    self.assertIn("per 100 ml", output)

    def test_declared_mass_basis_is_not_reinterpreted_from_volume_serving(self):
        self.write_panel(declared_basis="per_100g", serving={"amount": 30, "unit": "ml"})
        code, output = run(["normalize", self.panel, "--basis", "per_100g"])
        self.assertEqual(code, 0)
        self.assertIn("BASIS IN FORCE: per 100 g", output)
        code, output = run(["normalize", self.panel, "--basis", "per_serving"])
        self.assertEqual(code, 2)
        self.assertIn("cannot convert", output)

    def test_declared_volume_basis_is_not_reinterpreted_from_mass_net(self):
        self.write_panel(net_quantity={"amount": 250, "unit": "g"})
        code, output = run(["normalize", self.panel, "--basis", "per_100g"])
        self.assertEqual(code, 0)
        self.assertIn("BASIS IN FORCE: per 100 ml", output)
        code, output = run(["normalize", self.panel, "--basis", "per_container"])
        self.assertEqual(code, 2)
        self.assertIn("cannot convert", output)


class TestRulesCommand(unittest.TestCase):
    def test_rules_prints_citations_for_both_formats(self):
        for label_format, marker in (("US_2016", "21 CFR"), ("EU_1169", "EC guidance")):
            code, output = run(["rules", "--format", label_format])
            self.assertEqual(code, 0)
            self.assertIn(marker, output)


if __name__ == "__main__":
    unittest.main()
