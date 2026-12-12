"""
reference_enums — backend-owned copy of allowed enum values for profile fields.

Story 15.F1.2 (spec §4.1 F1.2).

These frozensets are seeded ONCE from the frontend option files at the time of
this PR. They are literals — not read from the frontend JSON at runtime. When
the frontend adds a new value, the backend receives an updated copy via a
follow-up PR.

Sources (all under knotify-frontend/src/config/):
  ALLOWED_RELIGIONS              ← options/religion.json
  ALLOWED_SECTS                  ← options/islamicSubsect.json
  ALLOWED_DISTRICTS              ← options/kashmirDistricts.json
  ALLOWED_EDUCATION_LEVELS       ← options/educationLevel.json
  ALLOWED_MARITAL_STATUSES       ← options/maritalStatus.json
  ALLOWED_PROFESSIONAL_CATEGORIES← options/professionalCategory.json
  ALLOWED_AVATAR_KEYS_MALE       ← male1..male17 (frontend story 18.F2.1)
  ALLOWED_AVATAR_KEYS_FEMALE     ← female1..female12 (frontend story 18.F2.1)
  ALLOWED_COUNTRIES              ← countries.ts (iso2 field, extracted via
                                   regex `iso2: '([A-Z]{2})'`; 195 codes as of
                                   2026-11-28)

EDUCATION_LEVEL_ORDINALS maps each education level string to its 1-based
ordinal (array index + 1 in educationLevel.json). Used by the deck filter to
compare minimum education thresholds.

Consumers: F4.3, F5.1, F5.2, F5.3.
"""

ALLOWED_RELIGIONS: frozenset = frozenset({
    "Islam",
    "Christianity",
    "Hinduism",
    "Sikhism",
    "Atheism/Agnostic",
    "Prefer not to say",
})

ALLOWED_SECTS: frozenset = frozenset({
    "Sunni",
    "Shia",
    "Ahmadiyya",
    "Sufi",
    "Ibadi",
    "Not Applicable",
    "Prefer not to say",
})

ALLOWED_DISTRICTS: frozenset = frozenset({
    "Srinagar",
    "Jammu",
    "Anantnag",
    "Baramulla",
    "Budgam",
    "Bandipora",
    "Ganderbal",
    "Kulgam",
    "Kupwara",
    "Pulwama",
    "Shopian",
    "Doda",
    "Kathua",
    "Kishtwar",
    "Poonch",
    "Rajouri",
    "Ramban",
    "Reasi",
    "Samba",
    "Udhampur",
    "Kargil",
    "Leh",
})

# educationLevel.json array order is preserved here — ordinals derive from
# position (index + 1).  Do not reorder without updating EDUCATION_LEVEL_ORDINALS.
ALLOWED_EDUCATION_LEVELS: frozenset = frozenset({
    "Elementary School Level",
    "High School (10th)",
    "Higher Secondary School (12th)",
    "Graduate And Above",
    "Medical Doctor / PHD",
})

# 1-based ordinals: "Elementary School Level" = 1 (lowest), "Medical Doctor / PHD" = 5 (highest).
# A candidate whose education_level ordinal >= caller's min_education_level ordinal is a match.
EDUCATION_LEVEL_ORDINALS: dict = {
    "Elementary School Level":        1,
    "High School (10th)":             2,
    "Higher Secondary School (12th)": 3,
    "Graduate And Above":             4,
    "Medical Doctor / PHD":           5,
}

ALLOWED_MARITAL_STATUSES: frozenset = frozenset({
    "Never Married",
    "Divorced",
    "Widowed",
})

ALLOWED_PROFESSIONAL_CATEGORIES: frozenset = frozenset({
    "Healthcare",
    "Medicine",
    "Medicine — Doctor (MBBS / MD / MS / DM)",
    "Medicine — PhD / Research",
    "Engineering",
    "Information Technology",
    "Finance",
    "Banking",
    "Law",
    "Education / Teaching",
    "Architecture",
    "Accounting",
    "Business / Management",
    "Marketing / Advertising",
    "Media / Journalism",
    "Science / Research",
    "Government / Public Sector",
    "Military / Defence",
    "Social Work / NGO",
    "Arts / Design / Creative",
    "Hospitality / Tourism",
    "Retail / Sales",
    "Agriculture / Farming",
    "Real Estate",
    "Transportation / Logistics",
    "Manufacturing / Industry",
    "Skilled Trade / Technician",
    "Student",
    "Internet",
})

# ISO 3166-1 alpha-2 codes.
# Seeded from knotify-frontend/src/config/countries.ts (all iso2 fields).
# 195 codes as of 2026-11-28.  Two-letter uppercase only.
ALLOWED_COUNTRIES: frozenset = frozenset({
    "AD", "AE", "AF", "AG", "AL", "AM", "AO", "AR", "AT", "AU",
    "AZ", "BA", "BB", "BD", "BE", "BF", "BG", "BH", "BI", "BJ",
    "BN", "BO", "BR", "BS", "BT", "BW", "BY", "BZ", "CA", "CF",
    "CG", "CH", "CL", "CM", "CN", "CO", "CR", "CU", "CV", "CY",
    "CZ", "DE", "DJ", "DK", "DM", "DO", "DZ", "EC", "EE", "EG",
    "ER", "ES", "ET", "FI", "FJ", "FM", "FR", "GA", "GB", "GD",
    "GE", "GH", "GM", "GN", "GQ", "GR", "GT", "GW", "GY", "HN",
    "HR", "HT", "HU", "ID", "IE", "IL", "IN", "IQ", "IR", "IS",
    "IT", "JM", "JO", "JP", "KE", "KG", "KH", "KI", "KM", "KN",
    "KP", "KR", "KW", "KZ", "LA", "LB", "LC", "LI", "LK", "LR",
    "LS", "LT", "LU", "LV", "LY", "MA", "MC", "MD", "ME", "MG",
    "MH", "MK", "ML", "MM", "MN", "MR", "MT", "MU", "MV", "MW",
    "MX", "MY", "MZ", "NA", "NE", "NG", "NI", "NL", "NO", "NP",
    "NR", "NZ", "OM", "PA", "PE", "PG", "PH", "PK", "PL", "PS",
    "PT", "PW", "PY", "QA", "RO", "RS", "RU", "RW", "SA", "SB",
    "SC", "SD", "SE", "SG", "SI", "SK", "SL", "SM", "SN", "SO",
    "SR", "SS", "ST", "SV", "SY", "SZ", "TD", "TG", "TH", "TJ",
    "TL", "TM", "TN", "TO", "TR", "TT", "TV", "TW", "TZ", "UA",
    "UG", "US", "UY", "UZ", "VA", "VC", "VE", "VN", "VU", "WS",
    "XK", "YE", "ZA", "ZM", "ZW",
})

ALLOWED_AVATAR_KEYS_MALE: frozenset = frozenset(f"male{i}" for i in range(1, 18))

ALLOWED_AVATAR_KEYS_FEMALE: frozenset = frozenset(f"female{i}" for i in range(1, 13))

__all__ = [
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
]
