# Konzept: Connectors für zusätzliche Zeiterfassungssysteme

Status: Schnittstelle umgesetzt, Jira als erster Connector · Stand: 2026-12-14

Wie man einen Connector schreibt, steht in der [Anleitung](../connectors.md). Dieses Dokument hält fest,
warum die Schnittstelle so aussieht und was noch geplant ist.

## Ausgangslage

Für mehrere Projekte muss Zeit neben MOCO und Jira zusätzlich in Kundensystemen gebucht werden:

- **Vertec (ZH.CH):** Pro Buchung braucht es Projekt und Phase. MOCO kennt oft nur „CH: Main“, Vertec dagegen
  „Konzept“, „Anforderungen“, „Backend“, „PM“ usw. Die Phase muss also pro Buchung gewählt werden.
- **SBB SAP Fiori:** Gebucht wird über eine SBB-spezifische „Time Entry API“ mit eigenem Service-Layer. Die
  Dokumentation ist spärlich, aber ein bestehendes SBB-Python-Projekt nutzt sie. Pro Buchung wird ein Favorit
  gewählt. Die Favoriten lassen sich über die API lesen.

Bisher werden diese Einträge von Hand aus MOCO übertragen. Ziel ist, dass Synk sie beim Buchen mitschreibt,
und dass weitere Systeme dazukommen können, ohne den Kern jedes Mal umzubauen.

## Wie Synk integriert

- **MOCO ist die Quelle der Wahrheit.** Jeder Eintrag entsteht zuerst in MOCO, danach spiegeln ihn die
  Connectors in ihre Systeme.
- **Kern, Terminal-Tool und App kennen nur die Connector-Schnittstelle.** Ein Connector ist eine Klasse unter
  `connectors/`, eingetragen in `connectors/__init__.py` (`CONNECTORS`).
- **Ein Eintrag trägt seine Verknüpfungen** als `links: {connector-id: werte}`, z.B.
  `{"jira": {"jira_key": "PROJ-1"}}`. Speichern, Ändern und Löschen in `logic.py` rufen jeden verknüpften
  Connector auf.
- **Jira ist der erste Connector** (`connectors/jira.py`) und die Vorlage für weitere.

Jira braucht keine gespeicherte Verknüpfung: Der Ticket-Key steht vorne in der MOCO-Beschreibung
(`description_prefix`, `split_description`), und den Worklog findet `JiraConnector.find_worklog` über Autor
und Startzeit. Eine Vertec-Phase oder ein SBB-Favorit lässt sich so nicht zurückgewinnen. Für diese Systeme
braucht es das [Verknüpfungs-Protokoll](#5-lokales-verknüpfungs-protokoll-geplant).

## Konzept

### 1. Connector-Schnittstelle (umgesetzt)

Ein Connector pro System, je eine Datei unter `connectors/`. Jeder Connector beschreibt sich selbst und kennt
nur sein eigenes System (`connectors/base.py`):

| Element | Zweck | Jira | Vertec (geplant) | SBB (geplant) |
| --- | --- | --- | --- | --- |
| `id`, `name` | Kennung (auch `.env`-Präfix) und Anzeigename | `jira` | `vertec` | `sbb_fiori` |
| `settings_form()` | Einstellungen | Instanzen: Server, E-Mail, Token, Projektschlüssel | URL, Token | URL, Benutzer, Passwort, Personalnummer |
| `from_env()`, `connect()` | Aus `.env` laden, Verbindung prüfen | | | |
| `applies_to(project)` | Für welche MOCO-Projekte der Connector gilt | alle | zugeordnete | zugeordnete |
| `fields(project)` | Felder pro Buchung | Ticket | Phase | Favorit |
| `check(field, value)` | Wert nachschlagen und bestätigen | Ticket-Zusammenfassung | | |
| `options(field, project)` | Werte zur Auswahl aus dem Zielsystem | eigene aktuelle Tickets | Phasen des Projekts | Favoriten |
| `resolve(raw, project)` | Eingaben prüfen, Werte zum Buchen liefern | | | |
| `create`, `update`, `delete` | Buchung anlegen, ändern, löschen; liefern `SyncResult` | Worklog | | |
| `label`, `undo_note` | Anzeige der Verknüpfung in der App | „PROJ-1“ | | |

Felder pro Buchung sind bisher nur Freitext mit optionalem Format, Nachschlagen und Auswahlliste. Für Vertec
und SBB kommt ein Auswahlfeld dazu.

### 2. Einstellungen (umgesetzt)

Ein Connector deklariert seine Einstellungen mit `SettingsForm` und `SettingField` (Typen `text`, `url`,
`email`, `secret`; optional, Grossbuchstaben; `repeatable` für mehrere benannte Einträge wie die
Jira-Instanzen). Die Basisklasse speichert sie in `.env`:

- einfach: `<ID>_<FELD>`, z.B. `VERTEC_API_TOKEN`
- mehrfach: `<ID>_INSTANCES="a,b"` und `<ID>_<NAME>_<FELD>`, z.B. `JIRA_WORK_API_TOKEN`

Sie prüft Pflichtfelder und schickt Geheimnisse nie ans Formular. Die App rendert pro Connector ein Panel aus
der Deklaration.

**Welche Connectors genutzt werden, entscheidet die Einrichtung:** Aktiv ist genau, was in `.env` eingerichtet
ist (`is_configured`). Die Einstellungen zeigen nur diese Connectors; die übrigen stehen unter „Add a
connector“. „Remove“ löscht beim Speichern alle Einträge des Connectors in `.env` (`settings_keys`), Tokens
eingeschlossen, ebenso die Einträge entfernter Instanzen. Wer nur Jira braucht, sieht nur Jira. Zugangsdaten liegen damit weiter in `.env`. Für Passwörter wie das der SBB-API wäre der
macOS-Schlüsselbund besser (siehe [Offene Fragen](#offene-fragen)).

### 3. Zuordnung pro Projekt (geplant)

Die Schnittstelle hat dafür `applies_to(project)`, und die App blendet die Felder eines Connectors nur bei
Projekten ein, für die er gilt. Jira gilt für alle Projekte. Für Vertec und SBB fehlt noch die Konfiguration,
welches MOCO-Projekt zu welchem Connector gehört, mit Einstellungen pro Projekt. Geplant in `settings.json`
im State-Ordner:

```json
{
  "connectors": {
    "4711": {"vertec": {"project": "ZH-123", "phase_default": "Konzept"}},
    "4800": {"sbb_fiori": {}}
  }
}
```

Ist für ein MOCO-Projekt kein Connector eingetragen, ändert sich am Ablauf nichts.

### 4. Zusatzfelder im Formular (umgesetzt)

Die App rendert die Felder pro Buchung aus der Deklaration der Connectors (`/api/status`), das Terminal-Tool
fragt sie danach ab. Nachschlagen und Auswahllisten laufen über generische Endpunkte:

- `GET /api/connectors/check?connector=…&field=…&value=…`
- `GET /api/connectors/options?connector=…&field=…&project_id=…`

Im Terminal ist jede Connector-ID ein Schritt in `QUESTION_ORDER` (z.B. `jira`). Connectors, die dort nicht
stehen, werden nach dem Task gefragt.

Noch offen: Pro Projekt die zuletzt gewählte Phase bzw. den Favoriten vorschlagen.

### 5. Lokales Verknüpfungs-Protokoll (geplant)

Kommt mit dem ersten Connector, der es braucht (Vertec). Es hält pro MOCO-Eintrag und Connector fest, was im
Zielsystem steht, und ob die letzte Übertragung geklappt hat. Darauf bauen auf:

- Ändern und Löschen übertragen sich auch dort korrekt, wo die Werte nicht in der MOCO-Beschreibung stehen.
- Die Timeline kann pro Eintrag ein Kennzeichen zeigen („✓ Vertec“, „⚠ SBB fehlgeschlagen“).
- Fehlgeschlagene Buchungen lassen sich mit „Erneut senden“ wiederholen.

#### Datei und Zugriff

- Eine SQLite-Datei `app/.state/links.sqlite`, neben `settings.json` (der Ordner ist in Git ignoriert).
- Ein neues Modul `ledger.py` im Wurzelordner kennt den Pfad und kapselt alle Zugriffe (`Ledger`-Klasse).
  Terminal-Tool und App erzeugen es in `setup_clients` bzw. im Service und geben es dem Kern als
  `config["ledger"]`, wie heute die Connectors. Fehlt es (z.B. in Tests), arbeitet der Kern wie heute.
- Terminal-Tool und App können gleichzeitig laufen. Jede Änderung ist eine kurze Transaktion; die Verbindung
  wartet bei Sperren (`timeout=5`). Mehr Abstimmung braucht es nicht.
- Das Schema trägt eine Versionsnummer (`PRAGMA user_version`). `Ledger` legt die Tabelle beim ersten Öffnen an
  und spielt spätere Änderungen anhand der Nummer ein.

#### Schema

Eine Tabelle `links`, eine Zeile pro MOCO-Eintrag und Connector. Primärschlüssel: (`moco_activity_id`,
`connector`).

| Spalte | Inhalt |
| --- | --- |
| `moco_activity_id` | ID des MOCO-Eintrags |
| `connector` | Connector-ID, z.B. `vertec` |
| `work_date` | Tag des Eintrags (`2026-12-14`), zum Laden pro Tag |
| `ref` | ID im Zielsystem, wenn der Connector eine liefert |
| `synced_values` | Werte, die zuletzt erfolgreich übertragen wurden (JSON), also was im Zielsystem steht |
| `synced_booking` | die `Booking` dazu (JSON: Datum, Start, Ende, Stunden, Kommentar) |
| `status` | `synced`, `pending` oder `failed` |
| `pending_action` | `create`, `update` oder `delete`, solange nicht `synced` |
| `pending_values`, `pending_booking` | Zielzustand der offenen Aktion (JSON) |
| `error` | letzte Warnung oder Fehlermeldung |
| `updated_at` | Zeitpunkt der letzten Änderung |

Die `Booking` wird mitgespeichert, weil ein Connector den alten Stand braucht, um seine Buchung
wiederzufinden (Jira sucht den Worklog über die Startzeit). So kommen Wiederholen und Löschen ohne MOCO aus.

#### Ablauf im Kern

Die Änderungen liegen in `TimeTracker._sync`, `save_entry`, `update_entry` und `delete_entry` (`logic.py`):

1. **MOCO-ID lesen.** `save_entry` übernimmt die ID aus der Antwort von `moco_post`
   (`response.json()["id"]`). Heute wird die Antwort verworfen.
2. **Vor dem Aufruf** des Connectors wird die Zeile mit `status = pending` und dem Zielzustand geschrieben.
   Bricht Synk mitten im Aufruf ab, bleibt sie `pending` und wird wie `failed` angezeigt.
3. **Nach dem Aufruf:**
   - Keine Warnung und keine Ausnahme: `status = synced`, `synced_*` = Zielzustand, `ref` aus dem Ergebnis.
     Nach einem erfolgreichen `delete` (oder einem `update`, das die Verknüpfung entfernt) wird die Zeile
     gelöscht.
   - Sonst: `status = failed`, `error` = Warnungen bzw. Fehlermeldung. `synced_*` bleibt, wie es war.
4. **Vorherige Werte:** Gibt es eine Zeile, bekommt der Connector bei `update` und `delete` ihre
   `synced_values` und `synced_booking` als `previous_values` und `previous`. Nur ohne Zeile (Einträge aus der
   Zeit vor dem Protokoll, von einem anderen Mac oder direkt in MOCO angelegt) gilt wie heute die
   MOCO-Beschreibung (`previous_entry`). Das Protokoll gewinnt, weil es festhält, was im Zielsystem
   tatsächlich steht; die Beschreibung kann in MOCO von Hand geändert worden sein.

Das gilt für alle Connectors, auch Jira: Jira liest seinen Key weiter aus der Beschreibung, bekommt aber
ebenfalls Kennzeichen und „Erneut senden“.

#### Erneut senden

Wiederholt die offene Aktion einer Zeile mit `failed` oder `pending`:

- `create`: `create(pending_booking, pending_values)`
- `update`: `update(pending_booking, pending_values, synced_booking, synced_values)`
- `delete`: `delete(synced_booking, synced_values)`

Danach gilt Schritt 3. Der MOCO-Eintrag wird dabei nicht angefasst. Weil Connectors nie doppelt buchen
dürfen, kann eine Wiederholung erneut scheitern (Jira legt einen nicht gefundenen Worklog nicht neu an).
Dafür gibt es neben „Erneut senden“ ein „Als erledigt markieren“: Es setzt `status = synced` und übernimmt den
Zielzustand, ohne den Connector aufzurufen.

Endpunkte (geplant): `/api/links/retry` und `/api/links/resolve` mit `activity_id` und `connector`. Die
Tagesansicht bekommt pro Eintrag die Zeilen des Tages (`work_date`) mitgeliefert.

#### Änderungen an der Connector-Schnittstelle

Die Schnittstelle bleibt bis auf zwei Punkte gleich:

- `SyncResult` bekommt ein Feld `ref: Optional[str]`. `create` und `update` setzen es, wenn das Zielsystem
  eine ID vergibt (Vertec, SBB). Jira braucht es nicht.
- `previous_values` enthält diese ID unter dem Schlüssel `_ref`. Schlüssel mit `_` am Anfang sind für Synk
  reserviert; `Field.id` darf nicht so beginnen.

#### Verwaiste Zeilen

Wird ein Eintrag ausserhalb von Synk in MOCO gelöscht, bleibt seine Zeile stehen. Beim Laden eines Tages
bekommen Zeilen ohne passenden MOCO-Eintrag `status = failed`, `pending_action = delete` und den Fehler
„In MOCO gelöscht“. Mit „Erneut senden“ wird die Buchung im Zielsystem dann ebenfalls gelöscht.

#### Tests

`Ledger` nimmt einen Pfad; Tests übergeben `":memory:"`. Zu prüfen sind mindestens: Zeile nach Erfolg und
nach Warnung, `pending` bei einer Ausnahme mitten im Aufruf, Vorrang des Protokolls vor der Beschreibung,
Erneut senden je Aktion, Als erledigt markieren, verwaiste Zeilen und das Einspielen einer Schema-Version.

### 6. Verhalten bei Fehlern (umgesetzt)

Zuerst wird in MOCO gebucht, danach in jedem Connector unabhängig. Was ein Connector meldet oder an Fehlern
durchlässt, wird zur Warnung; der MOCO-Eintrag wird nie zurückgenommen, und die übrigen Connectors laufen
weiter. Ist ein verknüpfter Connector nicht eingerichtet, sagt eine Warnung, dass der Eintrag dort von Hand
zu prüfen ist. Mit dem Protokoll bleibt eine fehlgeschlagene Buchung zusätzlich als `failed` stehen, bis sie
erneut gesendet wird.

## Abgrenzung

- **Keine Plugins von Dritten, die dynamisch nachgeladen werden.** Connectors halten Zugangsdaten zu
  Kundensystemen. Jeder Connector liegt deshalb geprüft im Repo und ist in `CONNECTORS` fest eingetragen.
- **Jira ist bereits umgebaut**, obwohl es anders funktioniert als Vertec und SBB (Ticket pro Buchung statt
  pro Projekt, Key in der Beschreibung). Es dient als Vorlage und hat die Schnittstelle an einem echten System
  erprobt. Was Jira nicht braucht (Protokoll, Auswahlfelder, Zuordnung pro Projekt), ist bewusst noch nicht
  gebaut.
- **Terminal und App sind beide angebunden.** Beide erzeugen ihre Felder aus denselben Deklarationen.
- **Kein Zurückrollen über Systeme hinweg.** Eine Buchung ist nicht transaktional über MOCO und die Connectors.
  Abweichungen werden als Warnung gemeldet und später über das Protokoll wiederholt, nicht automatisch
  rückgängig gemacht.

## Skalierung auf weitere Systeme

Pro neuem System kommen eine Connector-Datei mit Tests und ein Eintrag in `CONNECTORS` dazu. Einstellungs-Panel,
Felder im Buchungsformular und Fragen im Terminal entstehen aus der Deklaration. Kern, Formulare und Protokoll
bleiben gleich. Die Komplexität liegt im Kern (Synchronisieren, Ändern, Wiederholen); Connectors bleiben
bewusst einfach.

## Offene Fragen

- **SBB-Erreichbarkeit:** Die Anmeldung ist geklärt: Das SBB-Projekt nutzt Basic Auth über einen OData-Dienst
  (`TimeEntrySet`), Schreiben braucht zusätzlich einen CSRF-Token aus derselben Session. Offen ist, ob die
  `ui_base_url` aus dem Internet erreichbar ist oder nur aus dem SBB-Netz bzw. über VPN.
- **SBB-Ändern und -Löschen:** Unterstützt der Dienst `PUT`/`DELETE` auf `TimeEntrySet(…)`? Davon hängt ab, ob
  Synk SBB-Einträge später ändern kann oder nur anlegen. Ebenfalls noch aus dem SBB-Projekt zu lesen: die
  Felder eines Eintrags (`Entry.payload`) und der Endpunkt für Favoriten.
- **SBB-Passwort:** Es ist ein persönliches Passwort, kein API-Token. Es sollte im macOS-Schlüsselbund liegen,
  nicht im Klartext in `.env`. Dafür braucht `SettingField` eine Ablage ausserhalb von `.env`.
- **Vertec-Zugang:** Erlaubt die ZH.CH-Instanz Zugriffe über die Schnittstelle von aussen, und kann man selbst
  einen Token erzeugen? Das entscheidet der Kunde.
- **Regeln der Zielsysteme:** Andere Rundung, gesperrte Wochen, nur Tagessummen statt Einzelbuchungen? Das
  bestimmt, wie „Ändern“ umgesetzt werden kann.
- **Das Protokoll ist lokal pro Mac.** Einträge, die direkt in MOCO entstehen oder auf einem anderen Rechner
  gebucht werden, haben keine Verknüpfung. Vertretbar, aber bewusst zu entscheiden.

## Reihenfolge

1. ~~Connector-Schnittstelle, Jira als Connector, Einstellungen aus der Deklaration~~ (umgesetzt)
2. Verknüpfungs-Protokoll, Auswahlfeld, Zuordnung pro Projekt und Vertec
3. SBB SAP Fiori, sobald Erreichbarkeit und Ändern/Löschen geklärt sind
