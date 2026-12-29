# Installazione: API spese e import da Notion

## Formato della pagina Notion

Ogni pagina contiene le spese come testo libero. La proprietà **Select** `Valuta`
della pagina è obbligatoria (es. EUR, USD). Nel corpo non serve un'intestazione
Valuta, ma se c'è deve coincidere con la proprietà.

```text
9
Pizza 12
Taxi 8 B

10
Caffe 3
```

- Una riga `giorno` (solo numero, 1–31) imposta il giorno delle righe seguenti.
- `importo` alla fine della riga; `B` finale = spesa condivisa a metà.
- Il mese e l'anno sono quelli della prima osservazione nel fuso `SYNC_TIMEZONE`.
  Un giorno futuro rispetto a oggi causa errore.
- Il worker aggiunge ` ✅` alla riga dopo la scrittura nel registro. Le righe già
  spuntate al primo avvio sono ignorate.
- Cancellare o modificare una spesa già importata non blocca le nuove e non cambia
  il registro. Una riga modificata senza ✅ è trattata come nuova spesa.
- Per acquisti distinti ma identici usare paragrafi Notion separati.

## Importi

Cambio di riferimento storico ECB via Frankfurter, ultimo disponibile entro sette
giorni dalla data della spesa, mai futuro. EUR usa tasso 1. Valuta non supportata
o rete non disponibile: nessuna scrittura per quella pagina.

Gli importi sono convertiti e arrotondati al multiplo di 0,05 EUR più vicino
(`ROUND_HALF_UP`). Con `B` si divide prima il valore convertito e si arrotonda la
singola metà: quota personale e quota condivisa sono uguali.

## Accessi

1. Creare un'integrazione Notion con lettura e aggiornamento contenuti, collegata
   solo alle pagine delle spese.
2. Condividere il foglio Google con il service account come editor. Configurare
   gli ID dei fogli per anno in `[storage.google-sheets]` (vedi
   `config/expenses.example.toml`); i tab mensili devono esistere.
3. La classificazione usa un fornitore LLM scelto con `use` in `[classifier]`
   (profili `[classifier.*]` in `config/expenses.example.toml`):
   - `claude` (predefinito): la CLI `claude` con l'abbonamento. Installare Claude
     Code, eseguire `claude auth login` come utente di servizio e controllare che
     `claude auth status` riporti `authMethod: claude.ai`. Non copiare token a mano.
   - `mistral`: l'API Mistral (`base_url` https://api.mistral.ai/v1), con la key
     in `MISTRAL_API_KEY` nell'ambiente del servizio.

## Installazione sul server

```sh
cd /opt/money-ledger
python3 -m venv .venv
.venv/bin/pip install .
```

Configurazione, come root, con permessi 600 e proprietario l'utente di servizio:

```sh
sudo install -m 600 -o colf -g colf config/expenses.example.toml /etc/colf/expenses.toml
sudo install -m 600 -o colf -g colf deploy/env.example /etc/colf/money-ledger.env
```

Compilare entrambi i file: `/etc/colf/expenses.toml` è quello letto da
`EXPENSES_CONFIG_PATH`, `/etc/colf/money-ledger.env` quello letto dalle unit
(token, ID pagine, service account, fuso orario, percorso assoluto di `claude`).
I file in repository contengono solo segnaposto: i valori reali restano sul server.

Prova prima di attivare il timer, con l'ambiente del servizio:

```sh
sudo -u colf bash -c 'set -a; . /etc/colf/money-ledger.env; set +a; \
  cd /opt/money-ledger && PYTHONPATH=src EXPENSES_CONFIG_PATH=/etc/colf/expenses.toml \
  SYNC_STATE_PATH=/var/lib/colf/notion-sync.db SYNC_LOCK_PATH=/var/lib/colf/notion-sync.lock \
  .venv/bin/python -m expenses.importer.run --dry-run'
```

Il dry-run legge Notion e il foglio e può consumare il fornitore LLM configurato
(abbonamento Claude o credito API); non scrive né nel registro né nel journal
(crea solo il file di lock).

L'importazione reale non si lancia mai a mano senza `--dry-run`: si usa
`sudo systemctl start money-ledger-sync.service`, che esegue l'unit con lo stesso
ambiente, lo stesso journal e lo stesso lock del timer. Dopo la prima importazione
reale, la successiva non deve importare nulla.

Attivazione:

```sh
sudo cp deploy/money-ledger.service deploy/money-ledger-sync.service \
  deploy/money-ledger-sync.timer /etc/systemd/system/
sudo systemctl daemon-reload
# Il vecchio timer usa lo stesso journal: va disattivato prima di abilitare quello nuovo.
sudo systemctl disable --now colf-notion-sync.timer
sudo systemctl enable --now money-ledger.service money-ledger-sync.timer
systemctl list-timers money-ledger-sync.timer
journalctl -u money-ledger-sync.service
```

Il timer parte alle :00 e :30. L'import è one-shot e usa lo stesso file di lock
dell'API: un'importazione in corso fa saltare l'esecuzione successiva, e le scritture
dell'API ricevono 423 se il lock resta occupato oltre il timeout.

## Sviluppo e test

```sh
uv sync
uv run pytest
```

I test non usano rete: Notion, Google, Frankfurter e i fornitori LLM sono sostituiti da
fake, e lo storage da `MemoryStore`.

## Ripristino e limiti

- Backup del journal (`SYNC_STATE_PATH`, default `data/notion-sync.db`) con il
  timer fermo, insieme al foglio. Non eliminare né modificare il tab nascosto del
  registro importazioni: viene scritto insieme ai dati.
- Se manca la continuità tra journal e registro, il worker si ferma anziché
  reinserire righe già registrate: ripristinare un backup coerente prima di proseguire.
- Errore dopo la scrittura nel registro: alla esecuzione successiva si riprova
  solo il tick su Notion, senza duplicare.
- Notion non offre transazioni con Google: una modifica della pagina proprio tra la
  rilettura e il tick può non essere rilevata.
- Con `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` configurati, il worker avvisa al primo
  controllo fallito e tace finché uno non riesce.
