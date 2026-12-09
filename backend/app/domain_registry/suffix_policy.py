from dataclasses import dataclass

import idna
import tldextract

# Öffentliche Public Suffix List ohne private Plattform-Suffixe;
# gehostete Plattformen werden explizit in hosted_platforms.py behandelt.
_PSL_EXTRACTOR = tldextract.TLDExtract(
    cache_dir="/tmp/tldextract_cache",
    suffix_list_urls=(),
    include_psl_private_domains=False,
)


@dataclass(frozen=True)
class SuffixResolution:
    registrable_domain_ascii: str
    registrable_domain_unicode: str
    top_level_domain: str


def resolve_public_suffix(ascii_host: str) -> SuffixResolution:
    """
    Ermittelt die registrierbare DNS-Domain (eTLD+1) anhand der öffentlichen
    Public Suffix List (z. B. shop.example.co.uk -> example.co.uk).
    """
    extracted = _PSL_EXTRACTOR(ascii_host)
    if not extracted.domain or not extracted.suffix:
        raise ValueError(f"Hostname besitzt kein gültiges öffentliches Suffix: {ascii_host}")

    reg_ascii = f"{extracted.domain}.{extracted.suffix}".lower()
    try:
        reg_unicode = idna.decode(reg_ascii).lower()
    except idna.IDNAError as exc:
        raise ValueError(f"IDNA-Dekodierung fehlgeschlagen für: {reg_ascii}") from exc

    return SuffixResolution(
        registrable_domain_ascii=reg_ascii,
        registrable_domain_unicode=reg_unicode,
        top_level_domain=extracted.suffix.lower(),
    )