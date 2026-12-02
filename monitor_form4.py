import json
import os
import time
import xml.etree.ElementTree as ET
from pathlib import Path
import requests

STATE_FILE = Path(".state/seen_accessions.json")
MAX_SEEN = 3000
SEC_FEED_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type=4&company=&dateb=&owner=include&count=40&output=atom"
)


def load_seen() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return set(data) if isinstance(data, list) else set()
    except Exception:
        return set()


def save_seen(seen: set[str]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    trimmed = list(seen)[-MAX_SEEN:]
    STATE_FILE.write_text(json.dumps(trimmed), encoding="utf-8")


def send_discord_alert(webhook_url: str, message: str) -> None:
    if not webhook_url:
        print(message)
        return
    resp = requests.post(webhook_url, json={"content": message}, timeout=15)
    resp.raise_for_status()


def parse_form4_xml(xml_text: str, min_buy_usd: float) -> list[dict]:
    root = ET.fromstring(xml_text)

    issuer_name = (root.findtext(".//issuer/issuerName") or "Inconnu").strip()
    issuer_ticker = (root.findtext(".//issuer/issuerTradingSymbol") or "N/A").strip()
    owner_name = (
        root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "Initié"
    ).strip()

    is_director = (root.findtext(".//reportingOwner/reportingOwnerRelationship/isDirector") or "").strip().lower() in {"1", "true", "y", "yes"}
    is_officer = (root.findtext(".//reportingOwner/reportingOwnerRelationship/isOfficer") or "").strip().lower() in {"1", "true", "y", "yes"}
    officer_title = (root.findtext(".//reportingOwner/reportingOwnerRelationship/officerTitle") or "").strip()

    roles = []
    if is_director:
        roles.append("Director")
    if is_officer:
        roles.append(f"Officer ({officer_title})" if officer_title else "Officer")
    role_str = ", ".join(roles) if roles else "Initié"

    buys = []
    for tx in root.findall(".//nonDerivativeTransaction"):
        tx_code = (tx.findtext(".//transactionCoding/transactionCode") or "").strip().upper()
        if tx_code != "P":
            continue

        shares_txt = (tx.findtext(".//transactionAmounts/transactionShares/value") or "0").strip()
        price_txt = (tx.findtext(".//transactionAmounts/transactionPricePerShare/value") or "0").strip()
        tx_date = (tx.findtext(".//transactionDate/value") or "").strip()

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
                }
            )
    return buys


def find_xml_url(filing_url: str, headers: dict[str, str]) -> str | None:
    # Sur EDGAR, l'URL d'un dossier pointe souvent vers *-index.htm ou un répertoire
    if filing_url.endswith(".xml"):
        return filing_url
    resp = requests.get(filing_url, headers=headers, timeout=20)
    resp.raise_for_status()
    # Recherche simple d'un lien .xml de Form 4 dans la page d'index
    import re
    matches = re.findall(r'href="([^"]+\.xml)"', resp.text, flags=re.IGNORECASE)
    for m in matches:
        # Exclure les fichiers xsl de rendu visuel si un xml brut existe
        if "xsl" not in m.lower():
            if m.startswith("http"):
                return m
            if m.startswith("/"):
                return f"https://www.sec.gov{m}"
    return None


def main() -> None:
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    min_buy_usd = float(os.environ.get("MIN_BUY_USD", "10000"))

    if not user_agent or "@" not in user_agent:
        raise ValueError("Définissez SEC_USER_AGENT au format 'NomProjet contact@domaine.com'")

    headers = {
        "User-Agent": user_agent,
        "Accept-Encoding": "gzip, deflate",
    }

    seen = load_seen()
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
        time.sleep(0.2)  # Respecter les limites de débit de la SEC

        try:
            xml_url = find_xml_url(filing_url, headers)
            if not xml_url:
                continue
            time.sleep(0.2)
            xml_resp = requests.get(xml_url, headers=headers, timeout=20)
            xml_resp.raise_for_status()
            buys = parse_form4_xml(xml_resp.text, min_buy_usd)
            for b in buys:
                msg = (
                    f"**Insider Buy (Form 4 - Code P)**\n"
                    f"• **Société :** {b['company']} (`{b['ticker']}`)\n"
                    f"• **Initié :** {b['owner']} — *{b['role']}*\n"
                    f"• **Montant :** **${b['total_usd']:,.0f}** ({b['shares']:,.0f} actions @ ${b['price']:.2f})\n"
                    f"• **Date transaction :** {b['date'] or 'N/A'}\n"
                    f"• **Lien :** <{xml_url}>"
                )
                send_discord_alert(webhook_url, msg)
        except Exception as exc:
            print(f"Erreur sur {filing_url}: {exc}")

    save_seen(seen)


if __name__ == "__main__":
    main()
