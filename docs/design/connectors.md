# Konzept: Connectors für zusätzliche Zeiterfassungssysteme

Status: Entwurf · Stand: 2026-12-14

## Ausgangslage

Für mehrere Projekte muss Zeit neben MOCO und Jira zusätzlich in Kundensystemen gebucht werden:

- **Vertec (ZH.CH):** Pro Buchung braucht es Projekt und Phase. MOCO kennt oft nur „CH: Main“, Vertec dagegen
  „Konzept“, „Anforderungen“, „Backend“, „PM“ usw. Die Phase muss also pro Buchung gewählt werden.
- **SBB SAP Fiori:** Gebucht wird über eine SBB-spezifische „Time Entry API“ mit eigenem Service-Layer. Die
  Dokumentation ist spärlich, aber ein bestehendes SBB-Python-Projekt nutzt sie. Pro Buchung wird ein Favorit
  gewählt. Die Favoriten lassen sich über die API lesen.

Heute werden diese Einträge von Hand aus MOCO übertragen. Ziel ist, dass Synk sie beim Buchen mitschreibt, und
dass weitere Systeme dazukommen können, ohne den Kern jedes Mal umzubauen.

## Wie Synk heute integriert

- **MOCO ist die Quelle der Wahrheit.** Jeder Eintrag entsteht zuerst in MOCO.
- **Jira ist fest eingebaut**, an etwa vier Stellen:
  - Formularvalidierung: `SynkService._entry_data` in `app/service.py`
  - Schreiben: `TimeTracker.save_entry`, `update_entry`, `delete_entry` in `logic.py`
  - Einstellungen: `JIRA_*` in `.env`
  - Formular: `app/static/app.js`
- **Die Verknüpfung MOCO ↔ Jira wird nicht gespeichert, sondern hergeleitet.** Die Ticketnummer steht in der
  MOCO-Beschreibung, den Worklog findet `TimeTracker.find_jira_worklog` über Autor und Startzeit.

Diese Herleitung funktioniert nur, weil der Jira-Key in der Beschreibung steht. Eine Vertec-Phase oder ein
SBB-Favorit lässt sich aus dem MOCO-Eintrag nicht zurückgewinnen. Ohne gespeicherte Verknüpfung könnten
Einträge in Zusatzsystemen später nicht korrekt geändert oder gelöscht werden.

## Konzept

### 1. Connector-Schnittstelle

Ein Connector pro System, je eine Datei unter `connectors/`. Jeder Connector beschreibt sich selbst und kennt
nur sein eigenes System:

| Element | Zweck | Beispiel Vertec | Beispiel SBB |
| --- | --- | --- | --- |
| `id`, `name` | Kennung und Anzeigename | `vertec` | `sbb_fiori` |
| `settings_schema` | Zugangsdaten | URL, Token | URL, Anmeldung |
| `project_schema` | Einstellungen pro MOCO-Projekt | Vertec-Projekt, Standard-Phase | – |
| `entry_fields(project_cfg)` | Felder pro Buchung | Phase | Favorit |
| `options(field, context)` | Auswahllisten live aus dem Zielsystem, auch abhängige | Phasen des Projekts | Favoriten |
| `create(entry) → external_ref` | Buchung anlegen | | |
| `update(ref, entry)`, `delete(ref)` | Buchung ändern oder löschen | | |
| `test_connection()` | Einstellungen prüfen | | |

Skizze:

```python
class Connector(Protocol):
    id: str
    name: str
    settings_schema: List[Field]
    project_schema: List[Field]

    def entry_fields(self, project_cfg: dict) -> List[Field]: ...
    def options(self, field: str, context: dict) -> List[Option]: ...
    def create(self, entry: Entry, project_cfg: dict, fields: dict) -> str: ...
    def update(self, ref: str, entry: Entry, project_cfg: dict, fields: dict) -> str: ...
    def delete(self, ref: str) -> None: ...
    def test_connection(self) -> None: ...
```

Der Kern kennt weder Vertec noch SAP, nur diese Schnittstelle und eine fest eingetragene Liste der vorhandenen
Connectors (`connectors/__init__.py`).

### 2. Zuordnung pro Projekt

In `settings.json` im State-Ordner. Zugangsdaten bleiben in `.env`, später eventuell im Schlüsselbund.

```json
{
  "connectors": {
    "4711": {"vertec": {"project": "ZH-123", "phase_default": "Konzept"}},
    "4800": {"sbb_fiori": {}}
  }
}
```

Ist für ein MOCO-Projekt kein Connector eingetragen, ändert sich am Ablauf nichts.

### 3. Generische Zusatzfelder im Formular

Wählt man ein Projekt mit Connector, rendert das Formular dessen Felder aus `entry_fields`. Auswahllisten
kommen über einen generischen Endpunkt, z.B. `GET /api/connectors/<id>/options?field=…`. Pro Projekt merkt
sich Synk die zuletzt gewählte Phase bzw. den Favoriten. So muss die Oberfläche nicht für jedes neue System
umgebaut werden.

### 4. Lokales Verknüpfungs-Protokoll

Eine SQLite-Datei im State-Ordner:

| Spalte | Inhalt |
| --- | --- |
| `moco_activity_id` | MOCO-Eintrag |
| `connector` | z.B. `vertec` |
| `external_ref` | ID im Zielsystem |
| `fields` | gewählte Zusatzfelder (JSON) |
| `status` | `synced`, `pending`, `failed` |
| `error` | letzte Fehlermeldung |
| `updated_at` | Zeitpunkt |

Darauf bauen auf:

- Ändern und Löschen übertragen sich korrekt auf die externen Systeme.
- Die Timeline kann pro Eintrag ein Kennzeichen zeigen („✓ Vertec“, „⚠ SBB fehlgeschlagen“).
- Fehlgeschlagene Buchungen lassen sich mit „Erneut senden“ wiederholen.

### 5. Verhalten bei Fehlern

Wie heute bei Jira: Zuerst wird in MOCO gebucht, danach in jedem Connector unabhängig. Schlägt ein Connector
fehl, wird der MOCO-Eintrag nicht zurückgenommen. Es gibt eine Warnung, und die Buchung bleibt im Protokoll
als `failed` stehen, bis sie erneut gesendet wird.

## Abgrenzung

- **Keine Plugins von Dritten, die dynamisch nachgeladen werden.** Connectors halten Zugangsdaten zu
  Kundensystemen. Jeder Connector liegt deshalb geprüft im Repo.
- **Jira wird vorerst nicht umgebaut.** Jira funktioniert anders (Ticket pro Buchung, nicht pro Projekt, Key in
  der Beschreibung). Sobald Vertec und SBB die Schnittstelle bestätigt haben, kann Jira als dritter Connector
  nachgezogen werden.
- **Zuerst nur in der App.** Die CLI kann später über `QUESTION_ORDER` angebunden werden.

## Skalierung auf weitere Systeme

Pro neuem System kommen eine Connector-Datei mit Tests und ein Abschnitt in den Einstellungen dazu. Kern,
Formular und Protokoll bleiben gleich. Die Komplexität liegt im Kern (Synchronisieren, Ändern, Wiederholen);
Connectors bleiben bewusst einfach.

## Offene Fragen

- **SBB-Anmeldung:** Wie meldet sich das bestehende Python-Projekt an? Token oder Basic Auth ist einfach, SSO
  über Azure AD mit MFA ist das grösste Risiko des Vorhabens.
- **Vertec-Zugang:** Erlaubt die ZH.CH-Instanz Zugriffe über die Schnittstelle von aussen, und kann man selbst
  einen Token erzeugen? Das entscheidet der Kunde.
- **Regeln der Zielsysteme:** Andere Rundung, gesperrte Wochen, nur Tagessummen statt Einzelbuchungen? Das
  bestimmt, wie „Ändern“ umgesetzt werden kann.
- **Das Protokoll ist lokal pro Mac.** Einträge, die direkt in MOCO entstehen oder auf einem anderen Rechner
  gebucht werden, haben keine Verknüpfung. Vertretbar, aber bewusst zu entscheiden.

## Vorgeschlagene Reihenfolge

1. Verknüpfungs-Protokoll, Connector-Schnittstelle und Vertec (gut dokumentiert)
2. SBB SAP Fiori, sobald die Anmeldung geklärt ist
3. Optional: Jira als Connector umbauen
