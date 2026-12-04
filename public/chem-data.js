// ---- StudyFlow chemistry reference data (v1.11.91) ----
// Official Konkur 1406 scope — Sanjesh «منابع آزمون سراسری ۱۴۰۶»
// (20 Mehr 1405): شیمی ۱ print 1403, شیمی ۲ print 1404, شیمی ۳ print
// 1405. The official 1406 deletions list is NOT published yet; the
// 1405 list is the latest official one and per the user's rule its
// items are UNCONFIRMED for 1406, so they are NOT seeded. Seed = Tier A
// only, cross-checked against 3 independent sources (see
// ~/workspace/.scratch/konkur1406-chem-scope.md): the full 118-element
// table + 35 monoatomic ions (26 cations + 9 anions, one row per
// charge) + 23 polyatomic ions. NOTHING from the report's Excluded /
// Tier B sections is in this file — neither as Konkur content nor as
// "review" / "supplementary" content. No electron-configuration field
// (deleted for Z>36 in 1405; not in the spec).
// Persian names of elements 93-118 are standard transliteration, NOT
// verified against the printed book appendix.
// REFERENCE data only — it is never written to state.json and never
// touches state.reminders (user reminders stay separate in
// state.reminders.chem). The app loads this static file before app.js.
// Element: {z, sym, fa, en, g (group number, null for f-block "—"),
// p (period), b (block s/p/d/f)}. Ion charge is an integer (+n / -n).
const CHEM_ELEMENTS = [
  {
    "z": 1,
    "sym": "H",
    "fa": "هیدروژن",
    "en": "Hydrogen",
    "g": 1,
    "p": 1,
    "b": "s"
  },
  {
    "z": 2,
    "sym": "He",
    "fa": "هلیم",
    "en": "Helium",
    "g": 18,
    "p": 1,
    "b": "s"
  },
  {
    "z": 3,
    "sym": "Li",
    "fa": "لیتیم",
    "en": "Lithium",
    "g": 1,
    "p": 2,
    "b": "s"
  },
  {
    "z": 4,
    "sym": "Be",
    "fa": "بریلیم",
    "en": "Beryllium",
    "g": 2,
    "p": 2,
    "b": "s"
  },
  {
    "z": 5,
    "sym": "B",
    "fa": "بور",
    "en": "Boron",
    "g": 13,
    "p": 2,
    "b": "p"
  },
  {
    "z": 6,
    "sym": "C",
    "fa": "کربن",
    "en": "Carbon",
    "g": 14,
    "p": 2,
    "b": "p"
  },
  {
    "z": 7,
    "sym": "N",
    "fa": "نیتروژن",
    "en": "Nitrogen",
    "g": 15,
    "p": 2,
    "b": "p"
  },
  {
    "z": 8,
    "sym": "O",
    "fa": "اکسیژن",
    "en": "Oxygen",
    "g": 16,
    "p": 2,
    "b": "p"
  },
  {
    "z": 9,
    "sym": "F",
    "fa": "فلوئور",
    "en": "Fluorine",
    "g": 17,
    "p": 2,
    "b": "p"
  },
  {
    "z": 10,
    "sym": "Ne",
    "fa": "نئون",
    "en": "Neon",
    "g": 18,
    "p": 2,
    "b": "p"
  },
  {
    "z": 11,
    "sym": "Na",
    "fa": "سدیم",
    "en": "Sodium",
    "g": 1,
    "p": 3,
    "b": "s"
  },
  {
    "z": 12,
    "sym": "Mg",
    "fa": "منیزیم",
    "en": "Magnesium",
    "g": 2,
    "p": 3,
    "b": "s"
  },
  {
    "z": 13,
    "sym": "Al",
    "fa": "آلومینیوم",
    "en": "Aluminium",
    "g": 13,
    "p": 3,
    "b": "p"
  },
  {
    "z": 14,
    "sym": "Si",
    "fa": "سیلیسیم",
    "en": "Silicon",
    "g": 14,
    "p": 3,
    "b": "p"
  },
  {
    "z": 15,
    "sym": "P",
    "fa": "فسفر",
    "en": "Phosphorus",
    "g": 15,
    "p": 3,
    "b": "p"
  },
  {
    "z": 16,
    "sym": "S",
    "fa": "گوگرد",
    "en": "Sulfur",
    "g": 16,
    "p": 3,
    "b": "p"
  },
  {
    "z": 17,
    "sym": "Cl",
    "fa": "کلر",
    "en": "Chlorine",
    "g": 17,
    "p": 3,
    "b": "p"
  },
  {
    "z": 18,
    "sym": "Ar",
    "fa": "آرگون",
    "en": "Argon",
    "g": 18,
    "p": 3,
    "b": "p"
  },
  {
    "z": 19,
    "sym": "K",
    "fa": "پتاسیم",
    "en": "Potassium",
    "g": 1,
    "p": 4,
    "b": "s"
  },
  {
    "z": 20,
    "sym": "Ca",
    "fa": "کلسیم",
    "en": "Calcium",
    "g": 2,
    "p": 4,
    "b": "s"
  },
  {
    "z": 21,
    "sym": "Sc",
    "fa": "اسکاندیم",
    "en": "Scandium",
    "g": 3,
    "p": 4,
    "b": "d"
  },
  {
    "z": 22,
    "sym": "Ti",
    "fa": "تیتانیم",
    "en": "Titanium",
    "g": 4,
    "p": 4,
    "b": "d"
  },
  {
    "z": 23,
    "sym": "V",
    "fa": "وانادیم",
    "en": "Vanadium",
    "g": 5,
    "p": 4,
    "b": "d"
  },
  {
    "z": 24,
    "sym": "Cr",
    "fa": "کروم",
    "en": "Chromium",
    "g": 6,
    "p": 4,
    "b": "d"
  },
  {
    "z": 25,
    "sym": "Mn",
    "fa": "منگنز",
    "en": "Manganese",
    "g": 7,
    "p": 4,
    "b": "d"
  },
  {
    "z": 26,
    "sym": "Fe",
    "fa": "آهن",
    "en": "Iron",
    "g": 8,
    "p": 4,
    "b": "d"
  },
  {
    "z": 27,
    "sym": "Co",
    "fa": "کبالت",
    "en": "Cobalt",
    "g": 9,
    "p": 4,
    "b": "d"
  },
  {
    "z": 28,
    "sym": "Ni",
    "fa": "نیکل",
    "en": "Nickel",
    "g": 10,
    "p": 4,
    "b": "d"
  },
  {
    "z": 29,
    "sym": "Cu",
    "fa": "مس",
    "en": "Copper",
    "g": 11,
    "p": 4,
    "b": "d"
  },
  {
    "z": 30,
    "sym": "Zn",
    "fa": "روی",
    "en": "Zinc",
    "g": 12,
    "p": 4,
    "b": "d"
  },
  {
    "z": 31,
    "sym": "Ga",
    "fa": "گالیم",
    "en": "Gallium",
    "g": 13,
    "p": 4,
    "b": "p"
  },
  {
    "z": 32,
    "sym": "Ge",
    "fa": "ژرمانیم",
    "en": "Germanium",
    "g": 14,
    "p": 4,
    "b": "p"
  },
  {
    "z": 33,
    "sym": "As",
    "fa": "آرسنیک",
    "en": "Arsenic",
    "g": 15,
    "p": 4,
    "b": "p"
  },
  {
    "z": 34,
    "sym": "Se",
    "fa": "سلنیم",
    "en": "Selenium",
    "g": 16,
    "p": 4,
    "b": "p"
  },
  {
    "z": 35,
    "sym": "Br",
    "fa": "برم",
    "en": "Bromine",
    "g": 17,
    "p": 4,
    "b": "p"
  },
  {
    "z": 36,
    "sym": "Kr",
    "fa": "کریپتون",
    "en": "Krypton",
    "g": 18,
    "p": 4,
    "b": "p"
  },
  {
    "z": 37,
    "sym": "Rb",
    "fa": "روبیدیم",
    "en": "Rubidium",
    "g": 1,
    "p": 5,
    "b": "s"
  },
  {
    "z": 38,
    "sym": "Sr",
    "fa": "استرانسیم",
    "en": "Strontium",
    "g": 2,
    "p": 5,
    "b": "s"
  },
  {
    "z": 39,
    "sym": "Y",
    "fa": "ایتریم",
    "en": "Yttrium",
    "g": 3,
    "p": 5,
    "b": "d"
  },
  {
    "z": 40,
    "sym": "Zr",
    "fa": "زیرکونیم",
    "en": "Zirconium",
    "g": 4,
    "p": 5,
    "b": "d"
  },
  {
    "z": 41,
    "sym": "Nb",
    "fa": "نیوبیم",
    "en": "Niobium",
    "g": 5,
    "p": 5,
    "b": "d"
  },
  {
    "z": 42,
    "sym": "Mo",
    "fa": "مولیبدن",
    "en": "Molybdenum",
    "g": 6,
    "p": 5,
    "b": "d"
  },
  {
    "z": 43,
    "sym": "Tc",
    "fa": "تکنسیم",
    "en": "Technetium",
    "g": 7,
    "p": 5,
    "b": "d"
  },
  {
    "z": 44,
    "sym": "Ru",
    "fa": "روتنیم",
    "en": "Ruthenium",
    "g": 8,
    "p": 5,
    "b": "d"
  },
  {
    "z": 45,
    "sym": "Rh",
    "fa": "رودیم",
    "en": "Rhodium",
    "g": 9,
    "p": 5,
    "b": "d"
  },
  {
    "z": 46,
    "sym": "Pd",
    "fa": "پالادیم",
    "en": "Palladium",
    "g": 10,
    "p": 5,
    "b": "d"
  },
  {
    "z": 47,
    "sym": "Ag",
    "fa": "نقره",
    "en": "Silver",
    "g": 11,
    "p": 5,
    "b": "d"
  },
  {
    "z": 48,
    "sym": "Cd",
    "fa": "کادمیم",
    "en": "Cadmium",
    "g": 12,
    "p": 5,
    "b": "d"
  },
  {
    "z": 49,
    "sym": "In",
    "fa": "ایندیم",
    "en": "Indium",
    "g": 13,
    "p": 5,
    "b": "p"
  },
  {
    "z": 50,
    "sym": "Sn",
    "fa": "قلع",
    "en": "Tin",
    "g": 14,
    "p": 5,
    "b": "p"
  },
  {
    "z": 51,
    "sym": "Sb",
    "fa": "آنتیموان",
    "en": "Antimony",
    "g": 15,
    "p": 5,
    "b": "p"
  },
  {
    "z": 52,
    "sym": "Te",
    "fa": "تلوریم",
    "en": "Tellurium",
    "g": 16,
    "p": 5,
    "b": "p"
  },
  {
    "z": 53,
    "sym": "I",
    "fa": "ید",
    "en": "Iodine",
    "g": 17,
    "p": 5,
    "b": "p"
  },
  {
    "z": 54,
    "sym": "Xe",
    "fa": "زنون",
    "en": "Xenon",
    "g": 18,
    "p": 5,
    "b": "p"
  },
  {
    "z": 55,
    "sym": "Cs",
    "fa": "سزیم",
    "en": "Cesium",
    "g": 1,
    "p": 6,
    "b": "s"
  },
  {
    "z": 56,
    "sym": "Ba",
    "fa": "باریم",
    "en": "Barium",
    "g": 2,
    "p": 6,
    "b": "s"
  },
  {
    "z": 57,
    "sym": "La",
    "fa": "لانتان",
    "en": "Lanthanum",
    "g": 3,
    "p": 6,
    "b": "f"
  },
  {
    "z": 58,
    "sym": "Ce",
    "fa": "سریم",
    "en": "Cerium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 59,
    "sym": "Pr",
    "fa": "پرازئودیمیم",
    "en": "Praseodymium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 60,
    "sym": "Nd",
    "fa": "نئودیمیم",
    "en": "Neodymium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 61,
    "sym": "Pm",
    "fa": "پرومتیم",
    "en": "Promethium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 62,
    "sym": "Sm",
    "fa": "ساماریم",
    "en": "Samarium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 63,
    "sym": "Eu",
    "fa": "یوروپیم",
    "en": "Europium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 64,
    "sym": "Gd",
    "fa": "گادولینیم",
    "en": "Gadolinium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 65,
    "sym": "Tb",
    "fa": "تربیم",
    "en": "Terbium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 66,
    "sym": "Dy",
    "fa": "دیسپروزیم",
    "en": "Dysprosium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 67,
    "sym": "Ho",
    "fa": "هولمیم",
    "en": "Holmium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 68,
    "sym": "Er",
    "fa": "اربیم",
    "en": "Erbium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 69,
    "sym": "Tm",
    "fa": "تولیم",
    "en": "Thulium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 70,
    "sym": "Yb",
    "fa": "ایتربیم",
    "en": "Ytterbium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 71,
    "sym": "Lu",
    "fa": "لوتتیم",
    "en": "Lutetium",
    "g": null,
    "p": 6,
    "b": "f"
  },
  {
    "z": 72,
    "sym": "Hf",
    "fa": "هافنیم",
    "en": "Hafnium",
    "g": 4,
    "p": 6,
    "b": "d"
  },
  {
    "z": 73,
    "sym": "Ta",
    "fa": "تانتال",
    "en": "Tantalum",
    "g": 5,
    "p": 6,
    "b": "d"
  },
  {
    "z": 74,
    "sym": "W",
    "fa": "تنگستن",
    "en": "Tungsten",
    "g": 6,
    "p": 6,
    "b": "d"
  },
  {
    "z": 75,
    "sym": "Re",
    "fa": "رنیم",
    "en": "Rhenium",
    "g": 7,
    "p": 6,
    "b": "d"
  },
  {
    "z": 76,
    "sym": "Os",
    "fa": "اسمیم",
    "en": "Osmium",
    "g": 8,
    "p": 6,
    "b": "d"
  },
  {
    "z": 77,
    "sym": "Ir",
    "fa": "ایریدیم",
    "en": "Iridium",
    "g": 9,
    "p": 6,
    "b": "d"
  },
  {
    "z": 78,
    "sym": "Pt",
    "fa": "پلاتین",
    "en": "Platinum",
    "g": 10,
    "p": 6,
    "b": "d"
  },
  {
    "z": 79,
    "sym": "Au",
    "fa": "طلا",
    "en": "Gold",
    "g": 11,
    "p": 6,
    "b": "d"
  },
  {
    "z": 80,
    "sym": "Hg",
    "fa": "جیوه",
    "en": "Mercury",
    "g": 12,
    "p": 6,
    "b": "d"
  },
  {
    "z": 81,
    "sym": "Tl",
    "fa": "تالیم",
    "en": "Thallium",
    "g": 13,
    "p": 6,
    "b": "p"
  },
  {
    "z": 82,
    "sym": "Pb",
    "fa": "سرب",
    "en": "Lead",
    "g": 14,
    "p": 6,
    "b": "p"
  },
  {
    "z": 83,
    "sym": "Bi",
    "fa": "بیسموت",
    "en": "Bismuth",
    "g": 15,
    "p": 6,
    "b": "p"
  },
  {
    "z": 84,
    "sym": "Po",
    "fa": "پولونیم",
    "en": "Polonium",
    "g": 16,
    "p": 6,
    "b": "p"
  },
  {
    "z": 85,
    "sym": "At",
    "fa": "استاتین",
    "en": "Astatine",
    "g": 17,
    "p": 6,
    "b": "p"
  },
  {
    "z": 86,
    "sym": "Rn",
    "fa": "رادون",
    "en": "Radon",
    "g": 18,
    "p": 6,
    "b": "p"
  },
  {
    "z": 87,
    "sym": "Fr",
    "fa": "فرانسیم",
    "en": "Francium",
    "g": 1,
    "p": 7,
    "b": "s"
  },
  {
    "z": 88,
    "sym": "Ra",
    "fa": "رادیم",
    "en": "Radium",
    "g": 2,
    "p": 7,
    "b": "s"
  },
  {
    "z": 89,
    "sym": "Ac",
    "fa": "اکتینیم",
    "en": "Actinium",
    "g": 3,
    "p": 7,
    "b": "f"
  },
  {
    "z": 90,
    "sym": "Th",
    "fa": "توریم",
    "en": "Thorium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 91,
    "sym": "Pa",
    "fa": "پروتاکتینیم",
    "en": "Protactinium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 92,
    "sym": "U",
    "fa": "اورانیم",
    "en": "Uranium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 93,
    "sym": "Np",
    "fa": "نپتونیم",
    "en": "Neptunium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 94,
    "sym": "Pu",
    "fa": "پلوتونیم",
    "en": "Plutonium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 95,
    "sym": "Am",
    "fa": "امریسیم",
    "en": "Americium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 96,
    "sym": "Cm",
    "fa": "کوریم",
    "en": "Curium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 97,
    "sym": "Bk",
    "fa": "برکلیم",
    "en": "Berkelium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 98,
    "sym": "Cf",
    "fa": "کالیفرنیم",
    "en": "Californium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 99,
    "sym": "Es",
    "fa": "اینشتینیم",
    "en": "Einsteinium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 100,
    "sym": "Fm",
    "fa": "فرمیم",
    "en": "Fermium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 101,
    "sym": "Md",
    "fa": "مندلیویم",
    "en": "Mendelevium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 102,
    "sym": "No",
    "fa": "نوبلیم",
    "en": "Nobelium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 103,
    "sym": "Lr",
    "fa": "لارنسیم",
    "en": "Lawrencium",
    "g": null,
    "p": 7,
    "b": "f"
  },
  {
    "z": 104,
    "sym": "Rf",
    "fa": "رادرفوردیم",
    "en": "Rutherfordium",
    "g": 4,
    "p": 7,
    "b": "d"
  },
  {
    "z": 105,
    "sym": "Db",
    "fa": "دوبنیم",
    "en": "Dubnium",
    "g": 5,
    "p": 7,
    "b": "d"
  },
  {
    "z": 106,
    "sym": "Sg",
    "fa": "سیبورگیم",
    "en": "Seaborgium",
    "g": 6,
    "p": 7,
    "b": "d"
  },
  {
    "z": 107,
    "sym": "Bh",
    "fa": "بوریم",
    "en": "Bohrium",
    "g": 7,
    "p": 7,
    "b": "d"
  },
  {
    "z": 108,
    "sym": "Hs",
    "fa": "هاسیم",
    "en": "Hassium",
    "g": 8,
    "p": 7,
    "b": "d"
  },
  {
    "z": 109,
    "sym": "Mt",
    "fa": "مایتنریم",
    "en": "Meitnerium",
    "g": 9,
    "p": 7,
    "b": "d"
  },
  {
    "z": 110,
    "sym": "Ds",
    "fa": "دارمشتادیم",
    "en": "Darmstadtium",
    "g": 10,
    "p": 7,
    "b": "d"
  },
  {
    "z": 111,
    "sym": "Rg",
    "fa": "رونتگنیم",
    "en": "Roentgenium",
    "g": 11,
    "p": 7,
    "b": "d"
  },
  {
    "z": 112,
    "sym": "Cn",
    "fa": "کوپرنیسیم",
    "en": "Copernicium",
    "g": 12,
    "p": 7,
    "b": "d"
  },
  {
    "z": 113,
    "sym": "Nh",
    "fa": "نیهونیم",
    "en": "Nihonium",
    "g": 13,
    "p": 7,
    "b": "p"
  },
  {
    "z": 114,
    "sym": "Fl",
    "fa": "فلروویم",
    "en": "Flerovium",
    "g": 14,
    "p": 7,
    "b": "p"
  },
  {
    "z": 115,
    "sym": "Mc",
    "fa": "موسکوویم",
    "en": "Moscovium",
    "g": 15,
    "p": 7,
    "b": "p"
  },
  {
    "z": 116,
    "sym": "Lv",
    "fa": "لیورموریم",
    "en": "Livermorium",
    "g": 16,
    "p": 7,
    "b": "p"
  },
  {
    "z": 117,
    "sym": "Ts",
    "fa": "تنسین",
    "en": "Tennessine",
    "g": 17,
    "p": 7,
    "b": "p"
  },
  {
    "z": 118,
    "sym": "Og",
    "fa": "اوگانسون",
    "en": "Oganesson",
    "g": 18,
    "p": 7,
    "b": "p"
  }
];
// Monoatomic ion: {name, sym, chg, el}
const CHEM_MONO_IONS = [
  {
    "name": "یون هیدروژن",
    "sym": "H+",
    "chg": 1,
    "el": "هیدروژن"
  },
  {
    "name": "یون لیتیم",
    "sym": "Li+",
    "chg": 1,
    "el": "لیتیم"
  },
  {
    "name": "یون سدیم",
    "sym": "Na+",
    "chg": 1,
    "el": "سدیم"
  },
  {
    "name": "یون پتاسیم",
    "sym": "K+",
    "chg": 1,
    "el": "پتاسیم"
  },
  {
    "name": "یون روبیدیم",
    "sym": "Rb+",
    "chg": 1,
    "el": "روبیدیم"
  },
  {
    "name": "یون سزیم",
    "sym": "Cs+",
    "chg": 1,
    "el": "سزیم"
  },
  {
    "name": "یون نقره",
    "sym": "Ag+",
    "chg": 1,
    "el": "نقره"
  },
  {
    "name": "یون مس (I) — کوپرو",
    "sym": "Cu+",
    "chg": 1,
    "el": "مس"
  },
  {
    "name": "یون منیزیم",
    "sym": "Mg2+",
    "chg": 2,
    "el": "منیزیم"
  },
  {
    "name": "یون کلسیم",
    "sym": "Ca2+",
    "chg": 2,
    "el": "کلسیم"
  },
  {
    "name": "یون استرانسیم",
    "sym": "Sr2+",
    "chg": 2,
    "el": "استرانسیم"
  },
  {
    "name": "یون باریم",
    "sym": "Ba2+",
    "chg": 2,
    "el": "باریم"
  },
  {
    "name": "یون روی",
    "sym": "Zn2+",
    "chg": 2,
    "el": "روی"
  },
  {
    "name": "یون آهن (II) — فرو",
    "sym": "Fe2+",
    "chg": 2,
    "el": "آهن"
  },
  {
    "name": "یون مس (II) — کوپریک",
    "sym": "Cu2+",
    "chg": 2,
    "el": "مس"
  },
  {
    "name": "یون نیکل (II) — نیکلو",
    "sym": "Ni2+",
    "chg": 2,
    "el": "نیکل"
  },
  {
    "name": "یون کبالت (II) — کبالتو",
    "sym": "Co2+",
    "chg": 2,
    "el": "کبالت"
  },
  {
    "name": "یون منگنز (II) — منگانو",
    "sym": "Mn2+",
    "chg": 2,
    "el": "منگنز"
  },
  {
    "name": "یون قلع (II) — استانو",
    "sym": "Sn2+",
    "chg": 2,
    "el": "قلع"
  },
  {
    "name": "یون سرب (II) — پلمبو",
    "sym": "Pb2+",
    "chg": 2,
    "el": "سرب"
  },
  {
    "name": "یون کروم (II) — کرمو",
    "sym": "Cr2+",
    "chg": 2,
    "el": "کروم"
  },
  {
    "name": "یون جیوه (II) — مرکوریک",
    "sym": "Hg2+",
    "chg": 2,
    "el": "جیوه"
  },
  {
    "name": "یون آلومینیوم",
    "sym": "Al3+",
    "chg": 3,
    "el": "آلومینیوم"
  },
  {
    "name": "یون آهن (III) — فریک",
    "sym": "Fe3+",
    "chg": 3,
    "el": "آهن"
  },
  {
    "name": "یون کروم (III) — کرومیک",
    "sym": "Cr3+",
    "chg": 3,
    "el": "کروم"
  },
  {
    "name": "یون قلع (IV) — استانیک",
    "sym": "Sn4+",
    "chg": 4,
    "el": "قلع"
  },
  {
    "name": "هیدرید",
    "sym": "H-",
    "chg": -1,
    "el": "هیدروژن"
  },
  {
    "name": "فلورید",
    "sym": "F-",
    "chg": -1,
    "el": "فلوئور"
  },
  {
    "name": "کلرید",
    "sym": "Cl-",
    "chg": -1,
    "el": "کلر"
  },
  {
    "name": "برمید",
    "sym": "Br-",
    "chg": -1,
    "el": "برم"
  },
  {
    "name": "یدید",
    "sym": "I-",
    "chg": -1,
    "el": "ید"
  },
  {
    "name": "اکسید",
    "sym": "O2-",
    "chg": -2,
    "el": "اکسیژن"
  },
  {
    "name": "سولفید",
    "sym": "S2-",
    "chg": -2,
    "el": "گوگرد"
  },
  {
    "name": "نیترید",
    "sym": "N3-",
    "chg": -3,
    "el": "نیتروژن"
  },
  {
    "name": "فسفید",
    "sym": "P3-",
    "chg": -3,
    "el": "فسفر"
  }
];
// Polyatomic ion: {name, formula, chg, fa, tip}
const CHEM_POLY_IONS = [
  {
    "name": "آمونیوم",
    "formula": "NH4+",
    "chg": 1,
    "fa": "آمونیوم",
    "tip": "تنها کاتیون چنداتمی رایج جدول — بقیه چنداتمی‌ها آنیون‌اند"
  },
  {
    "name": "هیدروکسید",
    "formula": "OH-",
    "chg": -1,
    "fa": "هیدروکسید",
    "tip": "سازنده همه بازها؛ با فلزها هیدروکسید فلزی می‌سازد"
  },
  {
    "name": "نیترات",
    "formula": "NO3-",
    "chg": -1,
    "fa": "نیترات",
    "tip": "نمک‌های نیترات (کودها) — N با سه O"
  },
  {
    "name": "نیتریت",
    "formula": "NO2-",
    "chg": -1,
    "fa": "نیتریت",
    "tip": "«یت» یعنی یک اکسیژن کمتر از «ات» هم‌خانواده‌اش (NO3-)"
  },
  {
    "name": "هیدروژن‌کربنات",
    "formula": "HCO3-",
    "chg": -1,
    "fa": "هیدروژن‌کربنات (بی‌کربنات)",
    "tip": "جوش شیرین؛ گونه آمفوتریک — هم اسید هم باز (شیمی ۳ فصل ۱)"
  },
  {
    "name": "استات",
    "formula": "CH3COO-",
    "chg": -1,
    "fa": "استات (اتانوات)",
    "tip": "سرکه؛ تنها یون آلی رایج جدول"
  },
  {
    "name": "پرمنگنات",
    "formula": "MnO4-",
    "chg": -1,
    "fa": "پرمنگنات",
    "tip": "محلول بنفش آزمایشگاه؛ اکسنده قوی"
  },
  {
    "name": "سولفات",
    "formula": "SO4 2-",
    "chg": -2,
    "fa": "سولفات",
    "tip": "گچ و باریت؛ «ات» گوگرد با چهار O"
  },
  {
    "name": "سولفیت",
    "formula": "SO3 2-",
    "chg": -2,
    "fa": "سولفیت",
    "tip": "«یت» یعنی یک اکسیژن کمتر از سولفات"
  },
  {
    "name": "کربنات",
    "formula": "CO3 2-",
    "chg": -2,
    "fa": "کربنات",
    "tip": "سنگ آهک و پوسته تخم‌مرغ"
  },
  {
    "name": "کرومات",
    "formula": "CrO4 2-",
    "chg": -2,
    "fa": "کرومات",
    "tip": "زرد؛ Cr با چهار O"
  },
  {
    "name": "دی‌کرومات",
    "formula": "Cr2O7 2-",
    "chg": -2,
    "fa": "دی‌کرومات",
    "tip": "نارنجی معروف؛ «دی» یعنی دو کروم"
  },
  {
    "name": "فسفات",
    "formula": "PO4 3-",
    "chg": -3,
    "fa": "فسفات",
    "tip": "استخوان و DNA؛ تنها یون -3 جدول"
  },
  {
    "name": "پرکلرات",
    "formula": "ClO4-",
    "chg": -1,
    "fa": "پرکلرات",
    "tip": "«پر» یعنی بیشترین اکسیژن در خانواده کلر (۴ تا)"
  },
  {
    "name": "کلرات",
    "formula": "ClO3-",
    "chg": -1,
    "fa": "کلرات",
    "tip": "سه اکسیژن — الگوی «پر/—/یت/هیپو» را با Cl حفظ کن"
  },
  {
    "name": "کلریت",
    "formula": "ClO2-",
    "chg": -1,
    "fa": "کلریت",
    "tip": "دو اکسیژن"
  },
  {
    "name": "هیپوکلریت",
    "formula": "ClO-",
    "chg": -1,
    "fa": "هیپوکلریت",
    "tip": "«هیپو» یعنی کمترین اکسیژن (۱ تا)؛ سفیدکننده"
  },
  {
    "name": "سیانید",
    "formula": "CN-",
    "chg": -1,
    "fa": "سیانید",
    "tip": "C با N؛ سمی و معروف"
  },
  {
    "name": "پراکسید",
    "formula": "O2 2-",
    "chg": -2,
    "fa": "پراکسید",
    "tip": "دو اکسیژن با بار مجموع -2 (هر O بار -1 دارد، نه -2)"
  },
  {
    "name": "اگزالات",
    "formula": "C2O4 2-",
    "chg": -2,
    "fa": "اگزالات (اتان‌دیوات)",
    "tip": "دو کربن و چهار اکسیژن"
  },
  {
    "name": "هیدروژن‌سولفات",
    "formula": "HSO4-",
    "chg": -1,
    "fa": "هیدروژن‌سولفات (بی‌سولفات)",
    "tip": "سولفاتِ یک H گرفته — شیمی ۳ فصل ۱"
  },
  {
    "name": "هیدروژن‌فسفات",
    "formula": "HPO4 2-",
    "chg": -2,
    "fa": "هیدروژن‌فسفات",
    "tip": "فسفاتِ یک H گرفته — شیمی ۳ فصل ۱"
  },
  {
    "name": "دی‌هیدروژن‌فسفات",
    "formula": "H2PO4-",
    "chg": -1,
    "fa": "دی‌هیدروژن‌فسفات",
    "tip": "فسفاتِ دو H گرفته — شیمی ۳ فصل ۱"
  }
];
