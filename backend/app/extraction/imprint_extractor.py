from dataclasses import dataclass, field
from decimal import Decimal
import re

from app.extraction.types import EvidenceDraft, PageSnapshotInput

LEGAL_FORM_PATTERN = re.compile(
    r"\b([A-ZÄÖÜ0-9][A-Za-zÄÖÜäöüß0-9&.,' -]{2,75}?\s+"
    r"(?:GmbH\s*&\s*Co\.?\s*KG|UG\s*\(haftungsbeschränkt\)|GmbH|AG|OHG|KG|e\.?\s*K\.?|GbR))(?=\W|$)"
)

VAT_ID_PATTERN = re.compile(
    r"\b(DE\s?\d{9}|ATU\s?\d{8}|CHE[- ]?\d{3}\.\d{3}\.\d{3})\b",
    re.IGNORECASE,
)

REGISTER_PATTERN = re.compile(
    r"(?:Amtsgericht|Registergericht)\s+([A-ZÄÖÜ][A-Za-zÄÖÜäöüß -]{2,40})[,;\s]+"
    r"(HR[AB]\s*\d{1,8})",
    re.IGNORECASE,
)

POSTAL_CITY_PATTERN = re.compile(
    r"\b(\d{5})\s+([A-ZÄÖÜ][A-Za-zÄÖÜäöüß-]+(?:\s+(?:am|an\s+der|im|in\s+der|ob\s+der)\s+[A-ZÄÖÜ][A-Za-zÄÖÜäöüß-]+)?)\b"
)

EMAIL_PATTERN = re.compile(
    r"\b([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,12})\b"
)

PHONE_PATTERN = re.compile(
    r"(?:Tel\.?|Telefon|Phone)[:\s]*(\+?[0-9][0-9\s()/.-]{6,22}[0-9])",
    re.IGNORECASE,
)

IGNORED_EMAIL_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")

DECISION_MAKER_TRIGGER_PATTERN = re.compile(
    r"\b("
    r"Geschäftsführer(?:in|innen)?|"
    r"Geschäftsführung|"
    r"Inhaber(?:in)?|"
    r"Vertreten\s+durch(?:\s+die\s+Geschäftsführung|\s+den\s+Geschäftsführer|\s+den\s+Vorstand)?|"
    r"Vorstand(?:svorsitzende[rn]?)?|"
    r"Gründer(?:in)?"
    r")\s*:?\s+"
    r"((?:(?!\b(?:Geschäftsführer|Geschäftsführung|Inhaber|Vertreten\s+durch|Vorstand|Gründer)\b)"
    r"[^;|\n]){3,160})",
    re.IGNORECASE,
)

SENTENCE_END_PATTERN = re.compile(
    r"(?<!\bDr)(?<!\bProf)(?<!\bKfm)(?<!\bIng)(?<!\bDipl)\.(?:\s|$)"
)

STREET_SUFFIXES: tuple[str, ...] = (
    "str",
    "straße",
    "strasse",
    "weg",
    "gasse",
    "platz",
    "allee",
    "damm",
    "ring",
    "ufer",
    "chaussee",
)

DECISION_MAKER_STOP_BOUNDARY = re.compile(
    r"\b(?:Registergericht|Amtsgericht|Handelsregister|Telefon|Tel\.?|Fax|E-Mail|Email|Mail|"
    r"USt-?IdNr\.?|Umsatzsteuer|Steuernummer|HR[AB]\s*\d|Sitz|Anschrift|Adresse|Kontakt|"
    r"Inhaltlich|Verantwortlich|Angaben|Geschäftsführer|Geschäftsführung|Inhaber|Vorstand|"
    r"Vertreten|Gründer|Website|Web|Internet)\b",
    re.IGNORECASE,
)

PERSON_NAME_PATTERN = re.compile(
    r"^(?:(?:Prof\.|Dr\.|Dipl\.-(?:Kfm\.|Ing\.|Wirt\.-Ing\.))\s+){0,2}"
    r"[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?"
    r"(?:\s+[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?)?"
    r"(?:\s+(?:von|van|de|zu|der)){0,2}"
    r"\s+[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?$"
)

NON_PERSON_TOKENS: frozenset[str] = frozenset(
    {
        "gmbh",
        "ug",
        "ag",
        "kg",
        "ohg",
        "gbr",
        "mbh",
        "co",
        "verwaltungs",
        "verwaltung",
        "beteiligungs",
        "holding",
        "gesellschaft",
        "unternehmen",
        "manufaktur",
        "deutschland",
        "impressum",
        "kontakt",
        "datenschutz",
        "straße",
        "strasse",
        "platz",
        "allee",
        "ring",
    }
)


@dataclass(frozen=True)
class CompanyIdentityResult:
    legal_name: str | None
    legal_form: str | None
    vat_id: str | None
    registration_court: str | None
    registration_number: str | None
    postal_code: str | None
    city: str | None
    country_code: str | None
    contact_emails: list[str]
    contact_phones: list[str]
    is_german_relevant: bool
    evidences: list[EvidenceDraft]
    decision_makers: list[dict[str, str]] = field(default_factory=list)


def _snippet(text: str, match: re.Match[str], radius: int = 45) -> str:
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    return " ".join(text[start:end].split())[:240]


def _extract_legal_form(legal_name: str) -> str:
    lowered = legal_name.lower()
    if "gmbh" in lowered and "co." in lowered and "kg" in lowered:
        return "GmbH & Co. KG"
    if "haftungsbeschränkt" in lowered or lowered.endswith(" ug"):
        return "UG (haftungsbeschränkt)"
    if lowered.endswith(" gmbh"):
        return "GmbH"
    if lowered.endswith(" ag"):
        return "AG"
    if lowered.endswith(" ohg"):
        return "OHG"
    if lowered.endswith(" kg"):
        return "KG"
    if "e.k" in lowered or "e. k" in lowered:
        return "e.K."
    if lowered.endswith(" gbr"):
        return "GbR"
    return "other"


def _normalize_role(raw_role: str) -> str:
    lowered = " ".join(raw_role.lower().split())
    if "geschäftsführer" in lowered or "geschäftsführung" in lowered:
        if "geschäftsführerin" in lowered:
            return "Geschäftsführerin"
        return "Geschäftsführer"
    if "inhaberin" in lowered:
        return "Inhaberin"
    if "inhaber" in lowered:
        return "Inhaber"
    if "vorstand" in lowered:
        return "Vorstand"
    if "gründerin" in lowered:
        return "Gründerin"
    if "gründer" in lowered:
        return "Gründer"
    return "Vertreten durch"


def _extract_names_from_segment(segment: str) -> list[str]:
    trimmed = SENTENCE_END_PATTERN.split(segment, maxsplit=1)[0]
    boundary_match = DECISION_MAKER_STOP_BOUNDARY.search(trimmed)
    trimmed = trimmed[: boundary_match.start()] if boundary_match else trimmed
    # Ziffern (z. B. Hausnummer/PLZ) beenden den Namensabschnitt
    trimmed = re.split(r"\d", trimmed, maxsplit=1)[0].strip(" ,:-–—")
    if not trimmed:
        return []

    raw_candidates = re.split(r"\s*(?:,|/|&|\bund\b)\s*", trimmed)
    names: list[str] = []
    for raw in raw_candidates:
        candidate = " ".join(raw.split()).strip(" ,:-–—()")
        if not candidate or len(candidate) > 65:
            continue
        tokens = [tok.strip(".").lower() for tok in candidate.split()]
        if any(
            tok in NON_PERSON_TOKENS or tok.endswith(STREET_SUFFIXES)
            for tok in tokens
        ):
            continue
        if PERSON_NAME_PATTERN.match(candidate):
            names.append(candidate)
    return names


def extract_company_identity(
    pages: list[PageSnapshotInput],
    *,
    top_level_domain: str,
) -> CompanyIdentityResult:
    priority_order = {"imprint": 0, "contact": 1, "homepage": 2, "shipping": 3, "privacy": 4}
    ordered_pages = sorted(pages, key=lambda p: priority_order.get(p.page_category, 9))

    evidences: list[EvidenceDraft] = []
    legal_name: str | None = None
    legal_form: str | None = None
    vat_id: str | None = None
    reg_court: str | None = None
    reg_number: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country_code: str | None = None
    emails: list[str] = []
    phones: list[str] = []
    decision_makers: list[dict[str, str]] = []
    seen_dm_names: set[str] = set()

    for page in ordered_pages:
        text = page.text_content

        if legal_name is None:
            m_legal = LEGAL_FORM_PATTERN.search(text)
            if m_legal:
                candidate = " ".join(m_legal.group(1).split())
                legal_name = candidate
                legal_form = _extract_legal_form(candidate)
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="company_identity",
                        signal_key="legal_name",
                        signal_value=legal_name,
                        confidence=Decimal("0.900"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_legal),
                    )
                )

        if vat_id is None:
            m_vat = VAT_ID_PATTERN.search(text)
            if m_vat:
                vat_id = m_vat.group(1).replace(" ", "").upper()
                if vat_id.startswith("DE"):
                    country_code = country_code or "DE"
                elif vat_id.startswith("ATU"):
                    country_code = country_code or "AT"
                elif vat_id.startswith("CHE"):
                    country_code = country_code or "CH"
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="company_identity",
                        signal_key="vat_id",
                        signal_value=vat_id,
                        confidence=Decimal("0.970"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_vat),
                    )
                )

        if reg_number is None:
            m_reg = REGISTER_PATTERN.search(text)
            if m_reg:
                reg_court = f"Amtsgericht {m_reg.group(1).strip()}"
                reg_number = " ".join(m_reg.group(2).upper().split())
                country_code = country_code or "DE"
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="company_identity",
                        signal_key="commercial_register",
                        signal_value=f"{reg_court}, {reg_number}",
                        confidence=Decimal("0.950"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_reg),
                    )
                )

        if postal_code is None:
            m_addr = POSTAL_CITY_PATTERN.search(text)
            if m_addr:
                postal_code = m_addr.group(1)
                city = m_addr.group(2).strip()
                country_code = country_code or "DE"
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="address",
                        signal_key="postal_city",
                        signal_value=f"{postal_code} {city}",
                        confidence=Decimal("0.850"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_addr),
                    )
                )

        for m_mail in EMAIL_PATTERN.finditer(text):
            email_val = m_mail.group(1).lower()
            if email_val.endswith(IGNORED_EMAIL_EXTENSIONS):
                continue
            if email_val not in emails and len(emails) < 5:
                emails.append(email_val)
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="contact",
                        signal_key="email",
                        signal_value=email_val,
                        confidence=Decimal("0.920"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_mail),
                    )
                )

        for m_phone in PHONE_PATTERN.finditer(text):
            phone_val = " ".join(m_phone.group(1).split())
            if phone_val not in phones and len(phones) < 3:
                phones.append(phone_val)
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="contact",
                        signal_key="phone",
                        signal_value=phone_val,
                        confidence=Decimal("0.850"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_phone),
                    )
                )

        if page.page_category in ("imprint", "contact", "homepage") and len(decision_makers) < 5:
            dm_conf = (
                Decimal("0.900")
                if page.page_category in ("imprint", "contact")
                else Decimal("0.800")
            )
            for m_dm in DECISION_MAKER_TRIGGER_PATTERN.finditer(text):
                role = _normalize_role(m_dm.group(1))
                for person_name in _extract_names_from_segment(m_dm.group(2)):
                    key = person_name.lower()
                    if key in seen_dm_names or len(decision_makers) >= 5:
                        continue
                    seen_dm_names.add(key)
                    decision_makers.append({"name": person_name, "role": role})
                    evidences.append(
                        EvidenceDraft(
                            fetched_page_id=page.fetched_page_id,
                            signal_category="company_identity",
                            signal_key="decision_maker",
                            signal_value=f"{person_name} ({role})",
                            confidence=dm_conf,
                            source_url=page.url,
                            page_category=page.page_category,
                            evidence_snippet=_snippet(text, m_dm),
                        )
                    )

    if country_code is None and top_level_domain in ("de", "at", "ch"):
        country_code = top_level_domain.upper()

    is_german_relevant = bool(
        top_level_domain in ("de", "at", "ch")
        or country_code in ("DE", "AT", "CH")
        or (vat_id is not None and vat_id.startswith(("DE", "ATU", "CHE")))
        or legal_form is not None
    )

    return CompanyIdentityResult(
        legal_name=legal_name,
        legal_form=legal_form,
        vat_id=vat_id,
        registration_court=reg_court,
        registration_number=reg_number,
        postal_code=postal_code,
        city=city,
        country_code=country_code,
        contact_emails=emails,
        contact_phones=phones,
        is_german_relevant=is_german_relevant,
        evidences=evidences,
        decision_makers=decision_makers,
    )