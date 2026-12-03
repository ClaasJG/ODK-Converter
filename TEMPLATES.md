# Vorlagen

Für jede Einreichung eines Formulars erzeugt der Converter Word- und Excel-Dateien aus
Vorlagen. Ein Beispiel liegt in [examples/templates/](examples/templates/).

## Ablage

```
Vorlagenordner/
  Demo Inspektion/      ein Ordner pro Formular, benannt nach dem Formulartitel
    _config.xlsx        optional
    bericht.docx
    positionen.xlsx
```

- Der Ordnername ist der Formulartitel, genau so geschrieben. Zeichen außer Buchstaben,
  Ziffern, Leerzeichen und `_ - . , ( ) + &` werden zu `_` (`Prüfung 1/2` → `Prüfung 1_2`).
- Alle `.docx`- und `.xlsx`-Dateien im Ordner sind Vorlagen. Änderungen gelten sofort.
- Ohne `_config.xlsx` landet jede Vorlage unter
  `Ausgabeordner/<Formulartitel>/<Einreichungs-ID>/<Vorlage>`.

## `_config.xlsx`

Gibt es die Datei, werden nur die dort eingetragenen Vorlagen erzeugt. Erstes Blatt,
Zeile 1 sind die Überschriften, jede weitere Zeile ist ein Dokument:

| template | output | guard |
|---|---|---|
| bericht.docx | `Demo Inspektion/{{ site }}/{{ visit_date }}_bericht_{{ submission.id[:8] }}` | |
| schaden.docx | `Demo Inspektion/{{ site }}/schaden_{{ submission.id[:8] }}` | `condition == 'damaged'` |

- `output`: Pfad relativ zum Ausgabeordner. Fehlt die Endung, wird die der Vorlage
  angehängt. Bestehende Dateien werden überschrieben.
- `guard`: optionale Bedingung, z. B. `notes`, `items | length > 3`,
  `'urgent' in tags.split()`.

## Platzhalter

Schreibweise ist [Jinja](https://jinja.palletsprojects.com/): `{{ name }}`.

| Platzhalter | Inhalt |
|---|---|
| `{{ site }}` | Formularfeld über seinen `name` |
| `{{ gruppe.feld }}` | Feld in einer Gruppe |
| `items` | Wiederholungsgruppe, eine Liste |
| `{{ submission.id }}`, `.submitter`, `.submitted_at` | Daten der Einreichung |
| `{{ today }}`, `{{ now }}` | Datum / Zeitpunkt der Verarbeitung |

Auswahlfelder liefern den Namen der Option (`damaged`), nicht die Beschriftung.
Mehrfachauswahl liefert die Namen durch Leerzeichen getrennt. Datumsfelder sind Text
(`2026-12-03`).

Nützlich: `{{ today.strftime('%d.%m.%Y') }}`, `{{ notes or '–' }}`,
`{% if condition == 'damaged' %}Beschädigt{% else %}Gut{% endif %}`.

## Word

Platzhalter direkt in den Text schreiben.

- Tabellenzeile pro Position: eine Zeile `{%tr for item in items %}`, dann die Zeile mit
  `{{ item.item_name }}`, dann eine Zeile `{%tr endfor %}`.
- Bild: `{{ image(photo, width=80) }}` (mm; auch `height=`).

## Excel

Platzhalter in Zellen schreiben.

- Zeile pro Position: `{% for item in items %}` an den Anfang der ersten Zelle,
  `{% endfor %}` in die erste Zelle der Zeile darunter.
- Bild: ein Platzhalterbild auf die Zelle legen und in die Zelle
  `{% img image(photo, 4, 3) %}` schreiben (4:3 = Seitenverhältnis des Platzhalters).

## Fehler

Bei einem Fehler (fehlende Vorlage, Tippfehler in `output` oder `guard`, kaputte Vorlage)
wird nichts geschrieben und die Einreichung später erneut versucht. Nach mehreren
Versuchen wird sie in Central als „Hat Probleme“ markiert. Zum erneuten Versuch den
Prüfstatus in Central ändern.
