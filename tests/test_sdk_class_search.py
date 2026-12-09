"""Exercise class lookup against the installed Peach SDK reflection metadata."""
from __future__ import annotations

import unittest

from core.peach_sdk import peach_sdk_dir


@unittest.skipUnless(
    (peach_sdk_dir() / "Peach.Core.dll").is_file(),
    "Run ./setup.sh to install the Peach SDK",
)
class SDKClassSearchTests(unittest.TestCase):
    def search(self, query: str) -> str:
        from core.dotnet_tools import inspector

        return inspector.fuzzy_search(query)

    def test_full_string_name_exposes_members_despite_string_type(self) -> None:
        result = self.search("Peach.Core.Dom.String")
        self.assertIn("## Class: Peach.Core.Dom.String\n", result)
        self.assertIn(" Encoding {", result)
        self.assertIn(" DefaultValue {", result)
        self.assertNotIn("Found 2 matches", result)

    def test_full_data_element_name_exposes_members_despite_derived_types(self) -> None:
        result = self.search("Peach.Core.Dom.DataElement")
        self.assertIn("## Class: Peach.Core.Dom.DataElement\n", result)
        self.assertIn("[Property", result)

    def test_full_name_is_case_insensitive_and_trims_whitespace(self) -> None:
        self.assertEqual(
            self.search("  PEACH.CORE.DOM.STRING  "),
            self.search("Peach.Core.Dom.String"),
        )

    def test_ambiguous_partial_name_offers_selectable_full_names(self) -> None:
        result = self.search("Dom.String")
        self.assertIn("Found 2 matches", result)
        self.assertIn("Peach.Core.Dom.StringType", result)
        self.assertIn("Query one full class name", result)

    def test_unique_partial_name_still_exposes_members(self) -> None:
        self.assertIn("## Class: Peach.Core.Dom.StringType\n", self.search("Dom.StringType"))

    def test_descriptive_query_provides_recovery_guidance(self) -> None:
        result = self.search("Peach.Core.Dom.StringType ascii utf16")
        self.assertIn("No matches", result)
        self.assertIn("not member names or descriptive keywords", result)

    def test_empty_query_does_not_dump_all_types(self) -> None:
        result = self.search("  ")
        self.assertIn("Provide a partial or full class name", result)
        self.assertNotIn("Found", result)


if __name__ == "__main__":
    unittest.main()
