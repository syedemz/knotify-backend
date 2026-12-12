"""
Unit tests for knotify_obs.reference_enums

Story 15.F1.2 AC:
  - Each constant is non-empty
  - Each constant is a frozenset
  - EDUCATION_LEVEL_ORDINALS has the same keys as ALLOWED_EDUCATION_LEVELS
  - ALLOWED_COUNTRIES contains at least 190 codes
"""

import unittest


class TestReferenceEnumsConstants(unittest.TestCase):
    """
    Given the reference_enums module,
    when imported,
    then every exported constant has the correct type and is non-empty.
    """

    def _get_module(self):
        from knotify_obs import reference_enums
        return reference_enums

    def test_allowed_religions_is_nonempty_frozenset(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_RELIGIONS, frozenset)
        self.assertGreater(len(m.ALLOWED_RELIGIONS), 0)

    def test_allowed_sects_is_nonempty_frozenset(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_SECTS, frozenset)
        self.assertGreater(len(m.ALLOWED_SECTS), 0)

    def test_allowed_districts_is_nonempty_frozenset(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_DISTRICTS, frozenset)
        self.assertGreater(len(m.ALLOWED_DISTRICTS), 0)

    def test_allowed_education_levels_is_nonempty_frozenset(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_EDUCATION_LEVELS, frozenset)
        self.assertGreater(len(m.ALLOWED_EDUCATION_LEVELS), 0)

    def test_allowed_marital_statuses_is_nonempty_frozenset(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_MARITAL_STATUSES, frozenset)
        self.assertGreater(len(m.ALLOWED_MARITAL_STATUSES), 0)

    def test_allowed_professional_categories_is_nonempty_frozenset(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_PROFESSIONAL_CATEGORIES, frozenset)
        self.assertGreater(len(m.ALLOWED_PROFESSIONAL_CATEGORIES), 0)

    def test_allowed_countries_is_frozenset_with_at_least_190_codes(self):
        m = self._get_module()
        self.assertIsInstance(m.ALLOWED_COUNTRIES, frozenset)
        self.assertGreaterEqual(len(m.ALLOWED_COUNTRIES), 190)

    def test_education_level_ordinals_is_dict(self):
        m = self._get_module()
        self.assertIsInstance(m.EDUCATION_LEVEL_ORDINALS, dict)
        self.assertGreater(len(m.EDUCATION_LEVEL_ORDINALS), 0)


class TestEducationLevelOrdinalsConsistency(unittest.TestCase):
    """
    Given EDUCATION_LEVEL_ORDINALS and ALLOWED_EDUCATION_LEVELS,
    when compared,
    then EDUCATION_LEVEL_ORDINALS.keys() == ALLOWED_EDUCATION_LEVELS.
    """

    def test_ordinals_keys_match_allowed_education_levels_exactly(self):
        from knotify_obs import reference_enums

        ordinal_keys = frozenset(reference_enums.EDUCATION_LEVEL_ORDINALS.keys())
        self.assertEqual(ordinal_keys, reference_enums.ALLOWED_EDUCATION_LEVELS)

    def test_ordinals_values_are_1_indexed_integers(self):
        from knotify_obs import reference_enums

        values = sorted(reference_enums.EDUCATION_LEVEL_ORDINALS.values())
        expected = list(range(1, len(values) + 1))
        self.assertEqual(values, expected)


class TestAllowedCountriesContent(unittest.TestCase):
    """
    Given ALLOWED_COUNTRIES,
    when checked for specific known ISO 3166-1 alpha-2 codes,
    then it contains common entries.
    """

    def test_allowed_countries_contains_well_known_codes(self):
        from knotify_obs import reference_enums

        for code in ("US", "GB", "PK", "IN", "AF"):
            self.assertIn(
                code,
                reference_enums.ALLOWED_COUNTRIES,
                msg=f"Expected ISO code {code!r} in ALLOWED_COUNTRIES",
            )

    def test_allowed_countries_entries_are_two_letter_uppercase(self):
        from knotify_obs import reference_enums

        for code in reference_enums.ALLOWED_COUNTRIES:
            self.assertEqual(len(code), 2, msg=f"Code {code!r} is not 2 chars")
            self.assertEqual(code, code.upper(), msg=f"Code {code!r} is not uppercase")


class TestModulePublicApi(unittest.TestCase):
    """
    Given the reference_enums module,
    when imported,
    then all expected names are present in __all__.
    """

    def test_all_expected_names_in_module(self):
        from knotify_obs import reference_enums

        expected = {
            "ALLOWED_RELIGIONS",
            "ALLOWED_SECTS",
            "ALLOWED_DISTRICTS",
            "ALLOWED_EDUCATION_LEVELS",
            "ALLOWED_MARITAL_STATUSES",
            "ALLOWED_PROFESSIONAL_CATEGORIES",
            "ALLOWED_COUNTRIES",
            "ALLOWED_AVATAR_KEYS_MALE",
            "ALLOWED_AVATAR_KEYS_FEMALE",
            "EDUCATION_LEVEL_ORDINALS",
        }
        for name in expected:
            self.assertTrue(
                hasattr(reference_enums, name),
                msg=f"reference_enums missing {name!r}",
            )


class TestAvatarKeys(unittest.TestCase):
    """Story 16.F2.1: avatar keys match frontend story 18.F2.1."""

    def test_male_keys_are_male1_to_male17(self):
        from knotify_obs.reference_enums import ALLOWED_AVATAR_KEYS_MALE

        self.assertIsInstance(ALLOWED_AVATAR_KEYS_MALE, frozenset)
        self.assertEqual(ALLOWED_AVATAR_KEYS_MALE, {f"male{i}" for i in range(1, 18)})

    def test_female_keys_are_female1_to_female12(self):
        from knotify_obs.reference_enums import ALLOWED_AVATAR_KEYS_FEMALE

        self.assertIsInstance(ALLOWED_AVATAR_KEYS_FEMALE, frozenset)
        self.assertEqual(
            ALLOWED_AVATAR_KEYS_FEMALE, {f"female{i}" for i in range(1, 13)}
        )


if __name__ == "__main__":
    unittest.main()
