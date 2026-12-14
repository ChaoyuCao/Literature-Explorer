"""Curated high-impact biomedical journal catalogs, ISSN registries, and presets."""
import re

TOP_JOURNALS = (
    # CNS Core
    {
        "name": "Nature",
        "abbr": "Nature",
        "aliases": ("Nature",),
        "issns": ("0028-0836", "1476-4687"),
        "families": ("cns", "nature", "top-biomedical"),
    },
    {
        "name": "Science",
        "abbr": "Science",
        "aliases": ("Science",),
        "issns": ("0036-8075", "1095-9203"),
        "families": ("cns", "science", "top-biomedical"),
    },
    {
        "name": "Cell",
        "abbr": "Cell",
        "aliases": ("Cell",),
        "issns": ("0092-8674", "1097-4172"),
        "families": ("cns", "cell", "top-biomedical"),
    },
    # Nature Portfolio Top Sub-journals
    {
        "name": "Nature Medicine",
        "abbr": "Nat. Med.",
        "aliases": ("Nat Med", "Nat. Med.", "Nature Med"),
        "issns": ("1078-8956", "1546-170X"),
        "families": ("nature", "clinical", "top-biomedical"),
    },
    {
        "name": "Nature Biotechnology",
        "abbr": "Nat. Biotechnol.",
        "aliases": ("Nat Biotechnol", "Nat. Biotechnol.", "Nat Biotech", "Nat. Biotech."),
        "issns": ("1087-0156", "1546-1696"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Methods",
        "abbr": "Nat. Methods",
        "aliases": ("Nat Methods", "Nat. Methods", "Nat.Methods"),
        "issns": ("1548-7091", "1548-7105"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Genetics",
        "abbr": "Nat. Genet.",
        "aliases": ("Nat Genet", "Nat. Genet."),
        "issns": ("1061-4036", "1546-1718"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Immunology",
        "abbr": "Nat. Immunol.",
        "aliases": ("Nat Immunol", "Nat. Immunol."),
        "issns": ("1529-2908", "1529-2916"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Neuroscience",
        "abbr": "Nat. Neurosci.",
        "aliases": ("Nat Neurosci", "Nat. Neurosci."),
        "issns": ("1097-6256", "1546-1726"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Cell Biology",
        "abbr": "Nat. Cell Biol.",
        "aliases": ("Nat Cell Biol", "Nat. Cell Biol."),
        "issns": ("1465-7392", "1476-4679"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Chemical Biology",
        "abbr": "Nat. Chem. Biol.",
        "aliases": ("Nat Chem Biol", "Nat. Chem. Biol."),
        "issns": ("1552-4450", "1552-4469"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Structural & Molecular Biology",
        "abbr": "Nat. Struct. Mol. Biol.",
        "aliases": ("Nat Struct Mol Biol", "Nat. Struct. Mol. Biol.", "NSMB"),
        "issns": ("1545-9993", "1545-9985"),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Biomedical Engineering",
        "abbr": "Nat. Biomed. Eng.",
        "aliases": ("Nat Biomed Eng", "Nat. Biomed. Eng."),
        "issns": ("2157-846X",),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Microbiology",
        "abbr": "Nat. Microbiol.",
        "aliases": ("Nat Microbiol", "Nat. Microbiol."),
        "issns": ("2058-5276",),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Cancer",
        "abbr": "Nat. Cancer",
        "aliases": ("Nat Cancer", "Nat. Cancer"),
        "issns": ("2662-1347",),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Metabolism",
        "abbr": "Nat. Metab.",
        "aliases": ("Nat Metab", "Nat. Metab."),
        "issns": ("2522-5812",),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Aging",
        "abbr": "Nat. Aging",
        "aliases": ("Nat Aging", "Nat. Aging"),
        "issns": ("2662-8465",),
        "families": ("nature", "top-biomedical"),
    },
    {
        "name": "Nature Communications",
        "abbr": "Nat. Commun.",
        "aliases": ("Nat Commun", "Nat. Commun."),
        "issns": ("2041-1723",),
        "families": ("nature",),
    },
    # Science Family
    {
        "name": "Science Translational Medicine",
        "abbr": "Sci. Transl. Med.",
        "aliases": ("Sci Transl Med", "Sci. Transl. Med."),
        "issns": ("1946-6234", "1946-6242"),
        "families": ("science", "top-biomedical"),
    },
    {
        "name": "Science Immunology",
        "abbr": "Sci. Immunol.",
        "aliases": ("Sci Immunol", "Sci. Immunol."),
        "issns": ("2470-9468",),
        "families": ("science", "top-biomedical"),
    },
    {
        "name": "Science Signaling",
        "abbr": "Sci. Signal.",
        "aliases": ("Sci Signal", "Sci. Signal."),
        "issns": ("1945-0877", "1937-9145"),
        "families": ("science", "top-biomedical"),
    },
    {
        "name": "Science Advances",
        "abbr": "Sci. Adv.",
        "aliases": ("Sci Adv", "Sci. Adv."),
        "issns": ("2375-2548",),
        "families": ("science",),
    },
    # Cell Press Top Sub-journals
    {
        "name": "Immunity",
        "abbr": "Immunity",
        "aliases": ("Immunity",),
        "issns": ("1074-7613", "1097-4180"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Neuron",
        "abbr": "Neuron",
        "aliases": ("Neuron",),
        "issns": ("0896-6273", "1097-4199"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Cancer Cell",
        "abbr": "Cancer Cell",
        "aliases": ("Cancer Cell",),
        "issns": ("1535-6108", "1878-3686"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Cell Metabolism",
        "abbr": "Cell Metab.",
        "aliases": ("Cell Metab", "Cell Metab."),
        "issns": ("1550-4131", "1932-7420"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Cell Stem Cell",
        "abbr": "Cell Stem Cell",
        "aliases": ("Cell Stem Cell",),
        "issns": ("1934-5909", "1875-9777"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Molecular Cell",
        "abbr": "Mol. Cell",
        "aliases": ("Mol Cell", "Mol. Cell"),
        "issns": ("1097-2765", "1097-4164"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Developmental Cell",
        "abbr": "Dev. Cell",
        "aliases": ("Dev Cell", "Dev. Cell"),
        "issns": ("1534-5807", "1878-1551"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Cell Host & Microbe",
        "abbr": "Cell Host Microbe",
        "aliases": ("Cell Host Microbe", "Cell Host & Microbe"),
        "issns": ("1931-3128", "1934-6069"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Cell Systems",
        "abbr": "Cell Syst.",
        "aliases": ("Cell Syst", "Cell Syst."),
        "issns": ("2405-4712", "2405-4720"),
        "families": ("cell", "top-biomedical"),
    },
    {
        "name": "Med",
        "abbr": "Med",
        "aliases": ("Med (N Y)", "Cell Press Med"),
        "issns": ("2666-6340", "2666-6359"),
        "families": ("cell", "clinical"),
    },
    {
        "name": "Cell Reports",
        "abbr": "Cell Rep.",
        "aliases": ("Cell Rep", "Cell Rep."),
        "issns": ("2211-1247",),
        "families": ("cell",),
    },
    # Top Clinical Medicine
    {
        "name": "New England Journal of Medicine",
        "abbr": "N. Engl. J. Med.",
        "aliases": ("NEJM", "N Engl J Med", "N. Engl. J. Med.", "The New England Journal of Medicine"),
        "issns": ("0028-4793", "1533-4406"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "The Lancet",
        "abbr": "Lancet",
        "aliases": ("Lancet", "The Lancet"),
        "issns": ("0140-6736", "1474-547X"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "JAMA",
        "abbr": "JAMA",
        "aliases": ("JAMA", "Journal of the American Medical Association"),
        "issns": ("0098-7484", "1538-3598"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "BMJ",
        "abbr": "BMJ",
        "aliases": ("BMJ", "British Medical Journal"),
        "issns": ("0959-8138", "1756-1833"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "Annals of Internal Medicine",
        "abbr": "Ann. Intern. Med.",
        "aliases": ("Ann Intern Med", "Ann. Intern. Med."),
        "issns": ("0003-4819", "1539-3704"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "The Lancet Oncology",
        "abbr": "Lancet Oncol.",
        "aliases": ("Lancet Oncol", "Lancet Oncol.", "Lancet Oncology"),
        "issns": ("1470-2045", "1474-5488"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "The Lancet Neurology",
        "abbr": "Lancet Neurol.",
        "aliases": ("Lancet Neurol", "Lancet Neurol.", "Lancet Neurology"),
        "issns": ("1474-4422", "1474-4465"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "The Lancet Infectious Diseases",
        "abbr": "Lancet Infect. Dis.",
        "aliases": ("Lancet Infect Dis", "Lancet Infect. Dis.", "Lancet Infectious Diseases"),
        "issns": ("1473-3099", "1474-4457"),
        "families": ("clinical", "top-biomedical"),
    },
    {
        "name": "JAMA Oncology",
        "abbr": "JAMA Oncol.",
        "aliases": ("JAMA Oncol", "JAMA Oncol."),
        "issns": ("2374-2437", "2374-2445"),
        "families": ("clinical", "top-biomedical"),
    },
)

JOURNAL_PRESETS = {
    "cns": {
        "id": "cns",
        "label": "CNS Core",
        "subtitle": "Nature · Science · Cell",
        "description": "Flagship multidisciplinary journals: Nature, Science, and Cell.",
    },
    "nature": {
        "id": "nature",
        "label": "Nature Portfolio",
        "subtitle": "Nature + Nat. Methods, Nat. Med., Nat. Biotech & top sub-journals",
        "description": "Nature and its top-ranked biomedical and life-science research sub-journals.",
    },
    "science": {
        "id": "science",
        "label": "Science Family",
        "subtitle": "Science · Sci. Transl. Med. · Sci. Immunol. · Sci. Signal. · Sci. Adv.",
        "description": "AAAS Science and its flagship translational and biomedical sub-journals.",
    },
    "cell": {
        "id": "cell",
        "label": "Cell Press",
        "subtitle": "Cell · Immunity · Neuron · Cancer Cell · Mol. Cell · Cell Stem Cell",
        "description": "Cell and its premier life-science and biomedical sub-journals.",
    },
    "clinical": {
        "id": "clinical",
        "label": "Top Clinical Medicine",
        "subtitle": "NEJM · The Lancet · JAMA · BMJ · Nat. Med. · Lancet sub-journals",
        "description": "Premier general and specialty clinical medical journals.",
    },
    "top-biomedical": {
        "id": "top-biomedical",
        "label": "All Top Biomedical",
        "subtitle": "CNS + Nature / Science / Cell flagship sub-journals + Top Clinical",
        "description": "Combined flagship biomedical & multidisciplinary high-impact journal set.",
    },
}

ISSN_RE = re.compile(r"^\d{4}-?\d{3}[\dXx]$")


def _norm_name(value):
    return re.sub(r"[^a-z0-9&]+", "", str(value or "").casefold())


def normalize_issn(value):
    cleaned = re.sub(r"[^0-9Xx]", "", str(value or "")).upper()
    if len(cleaned) == 8:
        return f"{cleaned[:4]}-{cleaned[4:]}"
    return ""


_BY_NAME = {}
_BY_ISSN = {}
for _entry in TOP_JOURNALS:
    for _alias in (_entry["name"], _entry["abbr"], *_entry["aliases"]):
        _BY_NAME[_norm_name(_alias)] = _entry
    for _issn in _entry["issns"]:
        _BY_ISSN[normalize_issn(_issn)] = _entry


def preset_journals(preset_id):
    """Return all curated journal entries for a preset key."""
    key = str(preset_id or "").strip().lower()
    if key not in JOURNAL_PRESETS:
        supported = ", ".join(JOURNAL_PRESETS)
        raise ValueError(f"Unknown journal preset '{preset_id}'. Supported presets: {supported}.")
    return [j for j in TOP_JOURNALS if key in j["families"]]


def list_journal_presets():
    """Return serializable metadata for all curated presets and their journals."""
    out = []
    for key, meta in JOURNAL_PRESETS.items():
        journals = preset_journals(key)
        out.append({
            **meta,
            "journal_count": len(journals),
            "issn_count": sum(len(j["issns"]) for j in journals),
            "journals": [
                {"name": j["name"], "abbr": j["abbr"], "issns": list(j["issns"])}
                for j in journals
            ],
        })
    return out


def resolve_journal_selection(preset=None, journals=None):
    """Resolve preset name(s) and/or custom journal names/ISSNs into structured filter targets.

    Returns dict with:
      - 'issns': deduplicated canonical hyphenated ISSNs (list[str])
      - 'names': canonical journal names (list[str]) for matched curated journals
      - 'unmatched_names': free-text journal names without a known ISSN (list[str])
      - 'presets': normalized preset IDs applied (list[str])
    """
    issns = []
    names = []
    unmatched_names = []
    applied_presets = []

    def add_entry(entry):
        if entry["name"] not in names:
            names.append(entry["name"])
        for code in entry["issns"]:
            norm = normalize_issn(code)
            if norm and norm not in issns:
                issns.append(norm)

    if preset:
        preset_list = [preset] if isinstance(preset, str) else list(preset)
        for item in preset_list:
            for part in str(item).split(","):
                part = part.strip().lower()
                if not part:
                    continue
                for entry in preset_journals(part):
                    add_entry(entry)
                if part not in applied_presets:
                    applied_presets.append(part)

    if journals:
        journal_list = [journals] if isinstance(journals, str) else list(journals)
        for raw in journal_list:
            text = str(raw or "").strip()
            if not text:
                continue
            if '"' in text:
                raise ValueError("Journal filter text cannot contain double quotes.")
            if ISSN_RE.fullmatch(text):
                norm = normalize_issn(text)
                if norm in _BY_ISSN:
                    add_entry(_BY_ISSN[norm])
                elif norm and norm not in issns:
                    issns.append(norm)
            else:
                matched = _BY_NAME.get(_norm_name(text))
                if matched:
                    add_entry(matched)
                elif text not in unmatched_names:
                    unmatched_names.append(text)

    return {
        "presets": applied_presets,
        "issns": issns,
        "names": names,
        "unmatched_names": unmatched_names,
    }


def has_journal_selection(filters):
    if not filters:
        return False
    return bool(filters.get("journal_preset") or filters.get("journals"))
