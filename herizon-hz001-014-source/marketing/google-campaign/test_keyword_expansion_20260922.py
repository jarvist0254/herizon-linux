import unittest


class KeywordExpansionContractTests(unittest.TestCase):
    def test_expansion_has_exactly_ten_times_the_current_keyword_count(self):
        from keyword_expansion_20260922 import TARGETS, TOTAL_TARGET_KEYWORDS

        self.assertEqual(210, TOTAL_TARGET_KEYWORDS)
        self.assertEqual(210, sum(len(terms) for terms in TARGETS.values()))
        self.assertEqual(
            {
                "Line by JE Horizon | US": 90,
                "FilePerch | Store": 30,
                "OmniHorizon | Store": 30,
                "PyRe GPU | Store": 30,
                "Wittlet | Store": 30,
            },
            {name: len(terms) for name, terms in TARGETS.items()},
        )

    def test_terms_are_unique_specific_phrases_and_bid_is_capped(self):
        from keyword_expansion_20260922 import MAX_CPC_MICROS, SHORT_LEGACY_TERMS, TARGETS

        self.assertEqual(500_000, MAX_CPC_MICROS)
        for name, terms in TARGETS.items():
            self.assertEqual(len(terms), len({term.casefold() for term in terms}), name)
            short = {term for term in terms if len(term.split()) < 3}
            self.assertTrue(short.issubset(SHORT_LEGACY_TERMS), name)

    def test_validation_uses_sdk_request_objects(self):
        from google_sdk import sdk_client
        from keyword_expansion_20260922 import validation_request

        client = sdk_client()
        request = validation_request(client, "MutateAdGroupsRequest", [])

        self.assertTrue(request.validate_only)
        self.assertTrue(request.partial_failure is False)


if __name__ == "__main__":
    unittest.main()
