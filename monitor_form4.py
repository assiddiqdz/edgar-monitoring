import html
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
import requests

STATE_FILE = Path(".state/seen_accessions.json")
SIC_CACHE_FILE = Path(".state/cik_sic_cache.json")
MAX_SEEN = 5000

SEC_FEED_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type=4&company=&dateb=&owner=include&count=80&output=atom"
)

# Codes SIC exacts pour Biopharma / MedTech
BIOPHARMA_SIC = {
    "2833", "2834", "2835", "2836",
    "3841", "3842", "3843", "3844", "3845",
    "8731",
}

# Plages de codes SIC pour la Tech
TECH_SIC_RANGES = [
    (3570, 3579),  # Matériel informatique
    (3670, 3679),  # Semi-conducteurs et composants électroniques
    (7370, 7379),  # Logiciels, SaaS, services informatiques
]

# Analyse IA gratuite : Groq d'abord, Gemini en secours (dans cet ordre)
GROQ_MODELS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
]
GEMINI_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

ANALYSIS_PROMPT = (
    "Tu analyses des achats d'initiés (SEC Form 4). Réponds en français, "
    "3 lignes maximum. Base-toi uniquement sur les données JSON fournies, "
    "sans rien inventer. Souligne ce qui est notable : poids du poste, taille "
    "de l'achat par rapport aux titres déjà détenus (si connu). "
    "Aucun conseil d'investissement."
)


def is_target_sector(sic_code: str) -> tuple[bool, str]:
    code = (sic_code or "").strip()
    if not code.isdigit():
        return False, ""
    if code in BIOPHARMA_SIC:
        return True, "Biopharma / Santé"
    num = int(code)
    for start, end in TECH_SIC_RANGES:
        if start <= num <= end:
            return True, "Tech"
    return False, ""


def load_json_file(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json_file(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def send_telegram_alert(bot_token: str, chat_id: str, message: str) -> None:
    if not bot_token or not chat_id:
        print(message)
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()


def get_company_sic(cik: str, headers: dict[str, str], sic_cache: dict) -> tuple[str, str]:
    padded_cik = cik.zfill(10)
    if padded_cik in sic_cache:
        entry = sic_cache[padded_cik]
        return entry.get("sic", ""), entry.get("sicDescription", "")

    time.sleep(0.15)
    url = f"https://data.sec.gov/submissions/CIK{padded_cik}.json"
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    data = resp.json()

    sic = str(data.get("sic") or "").strip()
    sic_desc = str(data.get("sicDescription") or "").strip()
    sic_cache[padded_cik] = {"sic": sic, "sicDescription": sic_desc}
    return sic, sic_desc


def parse_form4_xml(xml_text: str, min_buy_usd: float) -> tuple[str, list[dict]]:
    root = ET.fromstring(xml_text)

    issuer_cik = (root.findtext(".//issuer/issuerCik") or "").strip()
    issuer_name = (root.findtext(".//issuer/issuerName") or "Inconnu").strip()
    issuer_ticker = (root.findtext(".//issuer/issuerTradingSymbol") or "N/A").strip()
    owner_name = (
        root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "Initié"
    ).strip()

    is_director = (
        root.findtext(".//reportingOwner/reportingOwnerRelationship/isDirector") or ""
    ).strip().lower() in {"1", "true", "y", "yes"}
    is_officer = (
        root.findtext(".//reportingOwner/reportingOwnerRelationship/isOfficer") or ""
    ).strip().lower() in {"1", "true", "y", "yes"}
    officer_title = (
        root.findtext(".//reportingOwner/reportingOwnerRelationship/officerTitle") or ""
    ).strip()

    roles = []
    if is_director:
        roles.append("Director")
    if is_officer:
        roles.append(f"Officer ({officer_title})" if officer_title else "Officer")
    role_str = ", ".join(roles) if roles else "Initié"

    buys = []
    for tx in root.findall(".//nonDerivativeTransaction"):
        tx_code = (
            tx.findtext(".//transactionCoding/transactionCode") or ""
        ).strip().upper()
        if tx_code != "P":
            continue

        shares_txt = (
            tx.findtext(".//transactionAmounts/transactionShares/value") or "0"
        ).strip()
        price_txt = (
            tx.findtext(".//transactionAmounts/transactionPricePerShare/value") or "0"
        ).strip()
        tx_date = (tx.findtext(".//transactionDate/value") or "").strip()

        after_txt = (
            tx.findtext(".//postTransactionAmounts/sharesOwnedFollowingTransaction/value")
            or ""
        ).strip()
        try:
            owned_after = float(after_txt)
        except ValueError:
            owned_after = None

        try:
            shares = float(shares_txt)
            price = float(price_txt)
        except ValueError:
            continue

        total_usd = shares * price
        if total_usd >= min_buy_usd:
            buys.append(
                {
                    "company": issuer_name,
                    "ticker": issuer_ticker,
                    "owner": owner_name,
                    "role": role_str,
                    "shares": shares,
                    "price": price,
                    "total_usd": total_usd,
                    "date": tx_date,
                    "owned_after": owned_after,
                }
            )
    return issuer_cik, buys


def find_xml_url(filing_url: str, headers: dict[str, str]) -> str | None:
    if filing_url.endswith(".xml"):
        return filing_url
    resp = requests.get(filing_url, headers=headers, timeout=20)
    resp.raise_for_status()
    matches = re.findall(r'href="([^"]+\.xml)"', resp.text, flags=re.IGNORECASE)
    for m in matches:
        if "xsl" not in m.lower():
            if m.startswith("http"):
                return m
            if m.startswith("/"):
                return f"https://www.sec.gov{m}"
    return None


def _ask_groq(model: str, api_key: str, data: dict) -> str:
    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "max_tokens": 800,  # marge : ces modèles "réfléchissent" avant de répondre
            "messages": [
                {"role": "system", "content": ANALYSIS_PROMPT},
                {"role": "user", "content": json.dumps(data)},
            ],
        },
        timeout=30,
    )
    if r.status_code in (404, 429, 500, 503):
        raise RuntimeError(f"HTTP {r.status_code}")
    r.raise_for_status()
    return (r.json()["choices"][0]["message"]["content"] or "").strip()


def _ask_gemini(model: str, api_key: str, data: dict) -> str:
    r = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={
            "systemInstruction": {"parts": [{"text": ANALYSIS_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(data)}]}],
            "generationConfig": {"maxOutputTokens": 300},
        },
        timeout=30,
    )
    if r.status_code in (404, 429, 500, 503):
        raise RuntimeError(f"HTTP {r.status_code}")
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()


def analyze_buy(data: dict) -> str:
    """Résumé IA gratuit : Groq d'abord, Gemini en secours. "" si tout échoue."""
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    attempts = []
    if groq_key:
        attempts += [(m, _ask_groq, groq_key) for m in GROQ_MODELS]
    if gemini_key:
        attempts += [(m, _ask_gemini, gemini_key) for m in GEMINI_MODELS]

    for model, fn, key in attempts:
        try:
            text = fn(model, key, data)
            if text:
                print(f"Analyse IA OK avec {model}")
                return text
            print(f"{model}: réponse vide, modèle suivant")
        except Exception as exc:
            print(f"{model} indisponible: {exc}")
    return ""


def main() -> None:
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    min_buy_usd = float(os.environ.get("MIN_BUY_USD", "10000"))

    if not user_agent or "@" not in user_agent:
        raise ValueError(
            "Définissez SEC_USER_AGENT au format 'NomProjet contact@domaine.com'"
        )

    headers = {
        "User-Agent": user_agent,
        "Accept-Encoding": "gzip, deflate",
    }

    seen_list = load_json_file(STATE_FILE, [])
    seen_list = seen_list if isinstance(seen_list, list) else []
    seen = set(seen_list)
    sic_cache = load_json_file(SIC_CACHE_FILE, {})
    if not isinstance(sic_cache, dict):
        sic_cache = {}

    feed_resp = requests.get(SEC_FEED_URL, headers=headers, timeout=20)
    feed_resp.raise_for_status()

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    atom_root = ET.fromstring(feed_resp.text)

    for entry in atom_root.findall("atom:entry", ns):
        entry_id = (entry.findtext("atom:id", namespaces=ns) or "").strip()
        link_el = entry.find("atom:link", ns)
        filing_url = (link_el.attrib.get("href") if link_el is not None else "").strip()

        key = entry_id or filing_url
        if not key or key in seen:
            continue

        seen.add(key)
        seen_list.append(key)
        time.sleep(0.15)

        try:
            xml_url = find_xml_url(filing_url, headers)
            if not xml_url:
                continue
            time.sleep(0.15)
            xml_resp = requests.get(xml_url, headers=headers, timeout=20)
            xml_resp.raise_for_status()

            issuer_cik, buys = parse_form4_xml(xml_resp.text, min_buy_usd)
            if not buys or not issuer_cik:
                continue

            sic, sic_desc = get_company_sic(issuer_cik, headers, sic_cache)
            matched, sector_label = is_target_sector(sic)
            if not matched:
                continue

            for b in buys:
                company = html.escape(b["company"])
                ticker = html.escape(b["ticker"])
                owner = html.escape(b["owner"])
                role = html.escape(b["role"])
                tx_date = html.escape(b["date"] or "N/A")
                safe_url = html.escape(xml_url)
                sector_info = html.escape(f"{sector_label} — SIC {sic} ({sic_desc})")

                analysis = analyze_buy(
                    {**b, "sector": sector_label, "sic_desc": sic_desc}
                )

                msg = (
                    f"<b>Insider Buy ({sector_label})</b>\n"
                    f"• <b>Société :</b> {company} (<code>{ticker}</code>)\n"
                    f"• <b>Secteur :</b> {sector_info}\n"
                    f"• <b>Initié :</b> {owner} — <i>{role}</i>\n"
                    f"• <b>Montant :</b> <b>${b['total_usd']:,.0f}</b> ({b['shares']:,.0f} actions @ ${b['price']:.2f})\n"
                    f"• <b>Date transaction :</b> {tx_date}\n"
                    f"• <a href=\"{safe_url}\">Voir le Form 4 sur SEC EDGAR</a>"
                    + (f"\n\n🤖 <i>{html.escape(analysis)}</i>" if analysis else "")
                )
                send_telegram_alert(bot_token, chat_id, msg)
        except Exception as exc:
            print(f"Erreur sur {filing_url}: {exc}")

    save_json_file(STATE_FILE, seen_list[-MAX_SEEN:])
    save_json_file(SIC_CACHE_FILE, sic_cache)


if __name__ == "__main__":
    main()
