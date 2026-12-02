"""Regras compartilhadas de normalização, geografia dinâmica, deduplicação e contratos."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import datetime as dt
import re
import unicodedata
from typing import Any

GENERIC_COMPANIES: frozenset[str] = frozenset({
    "confidencial",
    "empresa confidencial",
    "nao informado",
    "sigilosa",
    "empresa sigilosa",
    "anonima",
    "anonimo",
    "jobbol",
    "catho",
    "infojobs",
    "vagas com",
    "vagas.com",
    "robert half",
    "hays",
    "randstad",
    "adecco",
    "gi group",
    "manpower",
    "manpowergroup",
    "luandre",
    "metarh",
    "page personnel",
    "michael page",
    "kforce",
    "consultoria de rh",
})

# Catálogo completo das 27 UFs do Brasil: uf -> (nome do estado normalizado, principais cidades normalizadas)
BR_STATES_CATALOG: dict[str, tuple[str, tuple[str, ...]]] = {
    "ac": ("acre", ("rio branco",)),
    "al": ("alagoas", ("maceio",)),
    "ap": ("amapa", ("macapa",)),
    "am": ("amazonas", ("manaus",)),
    "ba": ("bahia", ("salvador", "lauro de freitas", "camacari", "feira de santana")),
    "ce": ("ceara", ("fortaleza",)),
    "df": ("distrito federal", ("brasilia", "taguatinga")),
    "es": ("espirito santo", ("vitoria", "vila velha", "serra")),
    "go": ("goias", ("goiania", "aparecida de goiania", "anapolis")),
    "ma": ("maranhao", ("sao luis",)),
    "mt": ("mato grosso", ("cuiaba",)),
    "ms": ("mato grosso do sul", ("campo grande",)),
    "mg": ("minas gerais", ("belo horizonte", "contagem", "betim", "uberlandia", "juiz de fora", "nova lima")),
    "pa": ("para", ("belem",)),
    "pb": ("paraiba", ("joao pessoa",)),
    "pr": ("parana", ("curitiba", "londrina", "maringa", "sao jose dos pinhais", "pinhais")),
    "pe": ("pernambuco", ("recife", "jaboatao dos guararapes", "olinda")),
    "pi": ("piaui", ("teresina",)),
    "rj": ("rio de janeiro", ("rio de janeiro", "niteroi", "duque de caxias", "nova iguacu", "sao goncalo")),
    "rn": ("rio grande do norte", ("natal",)),
    "rs": ("rio grande do sul", ("porto alegre", "canoas", "caxias do sul", "novo hamburgo", "sao leopoldo")),
    "ro": ("rondonia", ("porto velho",)),
    "rr": ("roraima", ("boa vista",)),
    "sc": ("santa catarina", ("florianopolis", "joinville", "blumenau", "itajai", "sao jose")),
    "sp": (
        "sao paulo",
        (
            "sao paulo",
            "grande sao paulo",
            "guarulhos",
            "osasco",
            "santo andre",
            "sao bernardo do campo",
            "sao caetano do sul",
            "diadema",
            "barueri",
            "alphaville",
            "campinas",
            "sorocaba",
            "ribeirao preto",
            "santos",
            "sao jose dos campos",
            "jundiai",
            "indaiatuba",
        ),
    ),
    "se": ("sergipe", ("aracaju",)),
    "to": ("tocantins", ("palmas",)),
}

ALL_BR_UF_CODES: tuple[str, ...] = tuple(BR_STATES_CATALOG.keys())
ALL_BR_STATE_NAMES: tuple[str, ...] = tuple(v[0] for v in BR_STATES_CATALOG.values())
ALL_BR_MAJOR_CITIES: tuple[str, ...] = tuple(
    dict.fromkeys(city for _st, cities in BR_STATES_CATALOG.values() for city in cities)
)

_PROTECTED_COUNTRY_STEMS: frozenset[str] = frozenset({
    "banco",
    "grupo",
    "rede",
    "casa",
    "loja",
    "lojas",
    "correios",
    "brasil",
})

_NON_GEO_LOCATIONS: frozenset[str] = frozenset({"brasil", "brazil", "remoto", "remote", ""})


def norm_text(text: str | None) -> str:
    """Remove acentos, converte para minúsculas e remove espaços extras."""
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return nfkd.encode("ascii", "ignore").decode("ascii").lower().strip()


def infer_allowed_states(perfil: dict | None) -> set[str]:
    """Infere as UFs permitidas para presencial/híbrido a partir das configurações do perfil."""
    if not perfil:
        return set()
    filtros = perfil.get("filtros_linkedin", {})
    allowed: set[str] = set()

    def _match_text_to_ufs(raw_text: str) -> None:
        t = norm_text(raw_text)
        if not t or t in _NON_GEO_LOCATIONS:
            return
        for uf, (state_name, cities) in BR_STATES_CATALOG.items():
            if re.search(rf"(?<!\w){re.escape(uf)}(?!\w)", t):
                allowed.add(uf)
                continue
            if re.search(rf"\b{re.escape(state_name)}\b", t):
                allowed.add(uf)
                continue
            if any(re.search(rf"\b{re.escape(c)}\b", t) for c in cities):
                allowed.add(uf)

    for raw_st in filtros.get("estados_permitidos_presencial") or []:
        _match_text_to_ufs(str(raw_st))

    for loc in filtros.get("localidades") or []:
        if not isinstance(loc, dict):
            continue
        modelos = [norm_text(m) for m in (loc.get("modelos") or [])]
        loc_str = str(loc.get("location") or "")
        # Ignora busca nacional exclusivamente remota (ex.: "Brasil", ["Remoto"])
        if modelos == ["remoto"] and norm_text(loc_str) in _NON_GEO_LOCATIONS:
            continue
        _match_text_to_ufs(loc_str)

    for city in filtros.get("cidades_permitidas_presencial") or []:
        _match_text_to_ufs(str(city))

    return allowed


def build_outside_geo_spec(perfil: dict | None) -> dict[str, list[str]]:
    """Constroi listas de estados, cidades e UFs fora do escopo geográfico configurado."""
    if not perfil:
        return {"outside_state_names": [], "outside_cities": [], "outside_uf_codes": []}

    filtros = perfil.get("filtros_linkedin", {})
    allowed_states = infer_allowed_states(perfil)
    allowed_cities_norm = {
        norm_text(c) for c in (filtros.get("cidades_permitidas_presencial") or []) if norm_text(c)
    }

    if not allowed_states and not allowed_cities_norm:
        return {"outside_state_names": [], "outside_cities": [], "outside_uf_codes": []}

    outside_state_names: list[str] = []
    outside_cities: list[str] = []
    outside_uf_codes: list[str] = []

    for uf, (state_name, cities) in BR_STATES_CATALOG.items():
        if allowed_states and uf not in allowed_states:
            outside_uf_codes.append(uf)
            outside_state_names.append(state_name)
            for c in cities:
                if c not in allowed_cities_norm:
                    outside_cities.append(c)
        elif allowed_cities_norm:
            # No próprio estado permitido, cidades não listadas (ex.: interior) ficam fora se houver whitelist explícita
            for c in cities:
                if c != state_name and c not in allowed_cities_norm:
                    outside_cities.append(c)

    return {
        "outside_state_names": list(dict.fromkeys(outside_state_names)),
        "outside_cities": list(dict.fromkeys(outside_cities)),
        "outside_uf_codes": list(dict.fromkeys(outside_uf_codes)),
    }


def matches_outside_geo(text: str, spec: dict[str, list[str]] | None) -> bool:
    """Detecta localidade fora do escopo evitando falsos positivos em siglas como Go-Live ou 8am."""
    if not spec:
        return False
    t = norm_text(text)
    if not t:
        return False

    names_and_cities = [*(spec.get("outside_state_names") or []), *(spec.get("outside_cities") or [])]
    if names_and_cities:
        names_re = "|".join(re.escape(x) for x in names_and_cities if x)
        if names_re and re.search(rf"\b(?:{names_re})\b", t):
            return True

    ufs = [u for u in (spec.get("outside_uf_codes") or []) if u]
    if ufs:
        uf_alt = "|".join(re.escape(u) for u in ufs)
        # Siglas de 2 letras exigem delimitador geográfico (vírgula, hífen, barra ou parênteses)
        uf_re = rf"(?:,\s*|\s*[-/]\s*|\(\s*)(?:{uf_alt})(?:\s*\)|\b(?=\s*(?:,|-|/|$|\bbrasil\b|\bbrazil\b)))"
        if re.search(uf_re, t):
            return True

    return False


_COUNTRY_SUFFIX_RE = re.compile(r"^(.*?)\s+(?:do\s+)?(?:brasil|brazil)$")
_CORPORATE_SUFFIX_RE = re.compile(
    r"^(.*?)\s+(?:"
    r"sistemas\s+inteligentes|"
    r"insurance\s+company|"
    r"tecnologia\s+da\s+informacao|"
    r"solucoes\s+inteligentes|"
    r"servicos\s+corporativos|"
    r"corporativo|corporativa|"
    r"group|international|global"
    r")$"
)

KNOWN_ATS_PORTALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Gupy", ("gupy.io", "gupy")),
    ("Pandapé", ("pandape",)),
    ("Sólides", ("solides",)),
    ("InfoJobs", ("infojobs",)),
    ("Catho", ("catho",)),
    ("Vagas.com", ("vagas.com",)),
    ("Indeed", ("indeed",)),
    ("Glassdoor", ("glassdoor",)),
    ("Greenhouse", ("greenhouse.io", "greenhouse")),
    ("Lever", ("lever.co", "lever")),
    ("Quickin", ("quickin.io", "quickin")),
    ("InHire", ("inhire.app", "inhire")),
    ("Avature", ("avature.net", "avature")),
    ("Workday", ("myworkdayjobs.com", "workday")),
    ("RHGestor", ("rhgestor",)),
    ("Empregare", ("empregare",)),
    ("Jobbol", ("jobbol",)),
    ("Compleo", ("compleo",)),
    ("Abler", ("abler.com.br", "abler")),
    ("Recrutei", ("recrutei.com.br", "recrutei")),
    ("Breezy HR", ("breezy.hr",)),
    ("Ashby", ("ashbyhq.com",)),
    ("SmartRecruiters", ("smartrecruiters.com", "smartrecruiters")),
    ("Workable", ("workable.com",)),
    ("BambooHR", ("bamboohr.com", "bamboohr")),
    ("SuccessFactors", ("successfactors",)),
    ("Trampos", ("trampos",)),
    ("GeekHunter", ("geekhunter",)),
    ("Google Jobs", ("google jobs", "google.com/search")),
    ("Adzuna", ("adzuna",)),
    ("Jooble", ("jooble",)),
)


def infer_ats_from_text(text: str) -> str:
    """Identifica ATS ou portal conhecido em texto/URL normalizado."""
    low = norm_text(text)
    if not low:
        return ""
    for canonical, patterns in KNOWN_ATS_PORTALS:
        for pat in patterns:
            if "." in pat or " " in pat or "/" in pat:
                if pat in low:
                    return canonical
            elif re.search(rf"(?<![a-z0-9]){re.escape(pat)}(?![a-z0-9])", low):
                return canonical
    return ""


def normalize_tipo_candidatura(tipo_candidatura: str, link_vaga: str = "") -> str:
    """Padroniza variantes como Externa->Externo e substitui domínios ATS brutos pelo nome canônico."""
    clean = str(tipo_candidatura or "").strip()
    low = norm_text(clean)
    if low == "easy apply":
        return "Easy Apply"
    if low in ("externo", "externa"):
        ats_url = infer_ats_from_text(link_vaga)
        return f"Externo ({ats_url})" if ats_url else "Externo"

    inner = clean
    m = re.match(r"^(?:extern[oa]|external)\s*\(([^)]+)\)\s*$", clean, flags=re.I)
    if m:
        inner = m.group(1).strip()

    ats = infer_ats_from_text(link_vaga) or infer_ats_from_text(inner)
    if ats:
        return f"Externo ({ats})"
    if not clean:
        return "Externo"
    if m:
        return f"Externo ({inner})"
    if "extern" in low:
        return re.sub(r"^extern[oa]\b", "Externo", clean, flags=re.I)
    return clean


def normalize_company_name(empresa: str) -> str:
    """Normaliza nome de empresa removendo acentos, sufixos societários, descritores corporativos e país."""
    emp_raw = norm_text(empresa)
    emp_raw = re.sub(r"\bs\s*/\s*a\b|\bs\.?\s*a\.?\b", " ", emp_raw)
    emp_clean = re.sub(
        r"\b(ltda|ltd|eireli|epp|me|holding|participacoes|inc|corp|corporation|llc|plc|gmbh)\b",
        " ",
        emp_raw,
    )
    emp = re.sub(r"[^a-z0-9]+", " ", emp_clean).strip()
    while emp:
        m_br = _COUNTRY_SUFFIX_RE.match(emp)
        if m_br:
            stem = m_br.group(1).strip()
            if len(stem) >= 4 and stem not in _PROTECTED_COUNTRY_STEMS:
                emp = stem
                continue
        m_corp = _CORPORATE_SUFFIX_RE.match(emp)
        if m_corp:
            stem = m_corp.group(1).strip()
            if len(stem) >= 3 and stem not in _PROTECTED_COUNTRY_STEMS:
                emp = stem
                continue
        break
    if not emp:
        emp = re.sub(r"[^a-z0-9]+", " ", emp_raw).strip()
    return emp


def _geo_paren_and_suffix_regex(extra_cities: Iterable[str] = ()) -> tuple[re.Pattern[str], re.Pattern[str]]:
    tokens = [
        "remoto",
        "remote",
        "hibrido",
        "hybrid",
        "presencial",
        "on[- ]site",
        "pcd",
        *ALL_BR_UF_CODES,
        *ALL_BR_STATE_NAMES,
        *ALL_BR_MAJOR_CITIES,
        *(norm_text(c) for c in extra_cities if norm_text(c)),
    ]
    alt = "|".join(dict.fromkeys(tokens))
    paren_re = re.compile(rf"\(\s*(?:{alt})\s*\)", flags=re.I)
    suffix_re = re.compile(
        rf"\s*[-|–—/]\s*(?:grande\s+[a-z\s]+|[a-z\s]+/\s*(?:{'|'.join(ALL_BR_UF_CODES)})|(?:{alt}))\b.*$",
        flags=re.I,
    )
    return paren_re, suffix_re


def clean_job_title_for_display(cargo_raw: str, extra_cities: Iterable[str] = ()) -> str:
    """Remove sufixos de localidade, UF, modelo de trabalho e pipes de um título de vaga."""
    raw = str(cargo_raw or "").strip()
    if not raw:
        return ""
    cargo_clean = re.sub(r"\s*\|\s*.*$", "", raw).strip()
    # Remove parentéticos geográficos/modalidade mantendo acentuação original quando possível
    paren_items = [
        "remoto",
        "remote",
        "h[ií]brido",
        "hybrid",
        "presencial",
        "on[- ]site",
        "pcd",
        *ALL_BR_UF_CODES,
        r"s[aã]o\s+paulo",
        "belo\\s+horizonte",
        "rio\\s+de\\s+janeiro",
        "curitiba",
        "porto\\s+alegre",
        r"florian[oó]polis",
        r"bras[ií]lia",
        "salvador",
        "fortaleza",
        "recife",
        r"goi[aâ]nia",
        *(re.escape(str(c).strip()) for c in extra_cities if str(c).strip()),
    ]
    paren_re = re.compile(rf"\s*\(\s*(?:{'|'.join(dict.fromkeys(paren_items))})\s*\)", flags=re.I)
    cargo_clean = paren_re.sub("", cargo_clean).strip()

    suffix_items = [
        r"grande\s+[\wÀ-ÿ\s]+",
        r"[\wÀ-ÿ\s]+\s*/\s*(?:" + "|".join(ALL_BR_UF_CODES) + r")\b",
        "remoto",
        "remote",
        "h[ií]brido",
        "hybrid",
        "presencial",
        "on[- ]site",
        "pcd",
        r"s[aã]o\s+paulo",
        "belo\\s+horizonte",
        "rio\\s+de\\s+janeiro",
        "curitiba",
        "porto\\s+alegre",
        r"florian[oó]polis",
        r"bras[ií]lia",
        "salvador",
        "fortaleza",
        "recife",
        r"goi[aâ]nia",
        *(re.escape(str(c).strip()) for c in extra_cities if str(c).strip()),
    ]
    # Remove também "- <UF>" explícito no final
    uf_end_re = re.compile(rf"\s*[-–—/]\s*(?:{'|'.join(ALL_BR_UF_CODES)})\s*$", flags=re.I)
    cargo_clean = uf_end_re.sub("", cargo_clean).strip()
    suffix_re = re.compile(rf"\s*[-–—/]\s*(?:{'|'.join(dict.fromkeys(suffix_items))}).*$", flags=re.I)
    cargo_clean = suffix_re.sub("", cargo_clean).strip()
    return cargo_clean


def job_fingerprint(empresa: str, cargo: str) -> str:
    """Gera chave normalizada empresa::cargo para deduplicação cross-portal."""
    emp = normalize_company_name(empresa)
    if not emp or emp in GENERIC_COMPANIES:
        return ""

    title_raw = norm_text(cargo)
    # Normaliza flexões de gênero: Analista(a), Coordenador(a), Operador/a -> forma neutra sem sufixo
    title_raw = re.sub(r"\(\s*[ao]\s*\)", "", title_raw)
    title_raw = re.sub(r"/[ao]\b", "", title_raw)

    paren_re, suffix_re = _geo_paren_and_suffix_regex(extra_cities=("bh", "poa", "bsb"))
    title_raw = paren_re.sub(" ", title_raw)
    title_raw = suffix_re.sub("", title_raw)
    # Limpa " - <UF>" no final caso ainda reste após sufixo
    title_raw = re.sub(rf"\s*[-|–—/]\s*(?:{'|'.join(ALL_BR_UF_CODES)})(?=\s*(?:$|/|,))", "", title_raw)
    title_raw = re.sub(r"\bpcd\b", " ", title_raw)
    title = re.sub(r"[^a-z0-9]+", " ", title_raw).strip()

    if not emp or not title:
        return ""
    return f"{emp}::{title}"


def active_seen_fingerprints(
    vagas: dict[str, dict[str, Any]],
    *,
    window_days: int = 30,
    today: dt.date | None = None,
    parse_date_fn: Callable[[str], dt.date | None] | None = None,
) -> set[str]:
    """Retorna fingerprints bloqueáveis (Aplicado/Rejeitado ou recentes dentro de window_days)."""
    ref = today or dt.date.today()
    fps: set[str] = set()
    for existing in vagas.values():
        fp = job_fingerprint(str(existing.get("Nome da Empresa") or ""), str(existing.get("Cargo") or ""))
        if not fp:
            continue
        st = str(existing.get("Status") or "")
        if st in ("Aplicado", "Rejeitado"):
            fps.add(fp)
            continue
        raw_date = str(existing.get("Data") or "").strip()
        d_ex: dt.date | None = None
        if parse_date_fn is not None:
            d_ex = parse_date_fn(raw_date)
        elif raw_date:
            try:
                d_ex = dt.date.fromisoformat(raw_date[:10])
            except ValueError:
                d_ex = None
        if d_ex is not None and (ref - d_ex).days <= window_days:
            fps.add(fp)
    return fps


def detect_other_excluded_contract(
    cargo: str,
    desc: str,
    excluded_contracts: Iterable[str],
) -> str:
    """Detecta regimes contratuais excluídos além de PJ (ex.: Cooperado, Intermitente, Estágio)."""
    desc_norm = norm_text(f"{cargo} {desc}")
    if not desc_norm:
        return ""
    for raw_ct in excluded_contracts:
        ct = norm_text(str(raw_ct or ""))
        if not ct or ct in ("pj", "pessoa juridica"):
            continue
        rx = re.compile(rf"(?:regime|contrato|vaga|modelo)[:\s-]*{re.escape(ct)}|(?<!\w){re.escape(ct)}(?!\w)")
        m = rx.search(desc_norm)
        if not m:
            continue
        snippet = desc_norm[max(0, m.start() - 25) : min(len(desc_norm), m.end() + 25)]
        if re.search(rf"\bnao\s+(?:(?:e|sera|aceitamos|contratamos)\s+)?(?:por\s+|regime\s+)?{re.escape(ct)}\b", snippet):
            continue
        return ct
    return ""
