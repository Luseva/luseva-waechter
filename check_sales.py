"""
LUSEVA Verkaufs-Wächter
-----------------------
Loggt sich bei CLEA Vend ein, liest auf der Seite "Überblick" den Monatsumsatz
und die Anzahl verkaufter Produkte und schickt eine Telegram-Nachricht, sobald
sich etwas erhöht hat.

Benötigte Umgebungsvariablen (als GitHub-Secrets hinterlegt):
  CLEA_EMAIL, CLEA_PASSWORD, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
"""

import json
import os
import re
import sys
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

BASE_URL = "https://cleavend.seco.com"
STATE_FILE = Path("state.json")

MONATE = {
    "JAN": "Januar", "FEB": "Februar", "MAR": "März", "APR": "April",
    "MAY": "Mai", "JUN": "Juni", "JUL": "Juli", "AUG": "August",
    "SEP": "September", "OCT": "Oktober", "NOV": "November", "DEC": "Dezember",
}


def env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Fehlende Einstellung: {name} (als GitHub-Secret anlegen)")
    return value


def euro_to_float(text: str) -> float:
    """'1.234,50 €' -> 1234.5"""
    match = re.search(r"(\d[\d.]*,\d{2})", text)
    if not match:
        raise ValueError(f"Kein Eurobetrag gefunden in: {text!r}")
    return float(match.group(1).replace(".", "").replace(",", "."))


def float_to_euro(value: float) -> str:
    """1234.5 -> '1.234,50 €'"""
    s = f"{value:,.2f}"  # 1,234.50
    return s.replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def send_telegram(text: str) -> None:
    token = env("TELEGRAM_TOKEN")
    chat_id = env("TELEGRAM_CHAT_ID")
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text},
        timeout=30,
    )
    if not r.ok:
        print("Telegram-Fehler:", r.status_code, r.text)


def card_text(page, title_start: str) -> tuple[str, str]:
    """Findet eine Kachel auf der Überblick-Seite anhand ihrer Überschrift
    (z. B. 'Sales ·') und gibt (Überschrift, ganzer Kacheltext) zurück."""
    heading = page.locator("h3", has_text=title_start).first
    heading.wait_for(timeout=60_000)
    card = heading.locator("xpath=../..")
    return heading.inner_text().strip(), card.inner_text()


def read_overview() -> dict:
    with sync_playwright() as p:
        # Den auf GitHub schon installierten Chrome nutzen (spart Installationszeit)
        browser = p.chromium.launch(channel="chrome")
        # Englische Oberfläche erzwingen, damit die Überschriften gleich bleiben
        context = browser.new_context(locale="en-US", timezone_id="Europe/Berlin")
        page = context.new_page()

        try:
            # 1) Einloggen
            page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded")
            pw_field = page.locator("input[type='password']")
            pw_field.wait_for(timeout=60_000)
            email_field = page.get_by_role("textbox").first
            email_field.click()
            # iPhone schreibt den ersten Buchstaben gern groß -> E-Mail klein schreiben
            email_field.press_sequentially(env("CLEA_EMAIL").lower(), delay=30)
            pw_field.click()
            pw_field.press_sequentially(env("CLEA_PASSWORD"), delay=30)
            print(
                "Login-Felder ausgefüllt:",
                len(email_field.input_value()), "Zeichen E-Mail,",
                len(pw_field.input_value()), "Zeichen Passwort",
            )
            page.get_by_role("button", name="Login").click()
            # Die Seite wechselt ohne Neuladen -> bis zu 60 s auf neue Adresse warten
            for i in range(120):
                if "/login" not in page.url:
                    break
                if i == 3:
                    # Fehlermeldung von CLEA (falls vorhanden) ins Protokoll schreiben
                    print("Login-Seite nach 2 s:", page.locator("body").inner_text()[-300:])
                if i == 10:
                    pw_field.press("Enter")  # zweiter Versuch per Enter-Taste
                page.wait_for_timeout(500)
            else:
                raise RuntimeError("Login bei CLEA hat nicht geklappt (E-Mail/Passwort prüfen)")

            # 2) Überblick öffnen und Werte lesen
            page.goto(f"{BASE_URL}/dashboards/overview", wait_until="domcontentloaded")
            sales_title, sales_text = card_text(page, "Sales ·")
            _, products_text = card_text(page, "Products ·")
        except Exception:
            print("Seite beim Fehler:", page.url)
            try:
                print(page.locator("body").inner_text()[:800])
            except Exception:
                pass
            raise
        finally:
            browser.close()

    # "Sales · DEC 2026" -> "DEC 2026"
    month = sales_title.split("·", 1)[1].strip().upper()
    sales = euro_to_float(sales_text)
    units_match = re.findall(r"\b(\d+)\b", products_text.split("\n", 1)[-1])
    units = int(units_match[-1]) if units_match else 0
    return {"month": month, "sales": sales, "units": units}


def month_name(month_key: str) -> str:
    parts = month_key.split()
    if len(parts) == 2 and parts[0][:3] in MONATE:
        return f"{MONATE[parts[0][:3]]} {parts[1]}"
    return month_key


def main() -> None:
    old = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else None

    try:
        now = read_overview()
    except Exception as exc:  # Login/Seite kaputt
        print("Fehler beim Lesen von CLEA:", exc)
        if old and not old.get("error"):
            send_telegram(
                "⚠️ Verkaufs-Wächter: CLEA konnte nicht gelesen werden. "
                "Ich versuche es weiter. Falls das länger so bleibt, bitte melden."
            )
        if old:
            old["error"] = True
            STATE_FILE.write_text(json.dumps(old))
        sys.exit(1)

    print("Aktueller Stand:", now)

    if old is None:
        send_telegram(
            "✅ LUSEVA Verkaufs-Wächter ist gestartet!\n"
            f"{month_name(now['month'])} bisher: {float_to_euro(now['sales'])} "
            f"· {now['units']} Stück"
        )
    else:
        if old.get("error"):
            send_telegram("✅ Verkaufs-Wächter läuft wieder.")

        # Neuer Monat -> Zähler fangen bei 0 an
        prev_sales = old["sales"] if old["month"] == now["month"] else 0.0
        prev_units = old["units"] if old["month"] == now["month"] else 0

        diff_sales = round(now["sales"] - prev_sales, 2)
        diff_units = now["units"] - prev_units

        if diff_sales > 0 or diff_units > 0:
            stueck = "1 Verkauf" if diff_units == 1 else f"{diff_units} Verkäufe"
            send_telegram(
                "💨 Neuer Verkauf bei LUSEVA!\n"
                f"+{float_to_euro(diff_sales)} ({stueck})\n\n"
                f"{month_name(now['month'])} gesamt: {float_to_euro(now['sales'])} "
                f"· {now['units']} Stück"
            )

    now["error"] = False
    STATE_FILE.write_text(json.dumps(now))


if __name__ == "__main__":
    main()
