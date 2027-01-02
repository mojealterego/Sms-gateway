# AI Control Plane — Sms-gateway

Repozytorium ma tenant-scoped warstwę AI dla kluczy providerów, katalogu
modeli GGUF i dynamicznego routingu.

## Kontrakty API

- `POST /v1/ai/providers` — zapisuje provider i klucz API; klucz jest szyfrowany
  AES-GCM i nigdy nie wraca w odpowiedzi.
- `GET /v1/ai/providers` — zwraca wyłącznie metadane i fingerprint klucza.
- `POST /v1/ai/models` — rejestruje plik GGUF z repozytorium Hugging Face,
  revision, zadaniami i opcjonalnym oczekiwanym SHA-256.
- `GET /v1/ai/models` — katalog tenantowy modeli.
- `POST /v1/ai/models/{id}/download` — pobiera model przez HTTPS z dozwolonej
  domeny Hugging Face, ogranicza rozmiar, blokuje redirecty, zapisuje plik przez
  `.part`, liczy SHA-256 i atomowo zmienia status na `READY`.
- `POST /v1/ai/models/{id}/upload` — przyjmuje lokalny plik `.gguf` przez
  multipart, stosuje ten sam limit rozmiaru, atomowy zapis i kontrolę SHA-256.
- `POST /v1/ai/route` — wybiera gotowy model GGUF według zadania i priorytetu.
- `POST /v1/ai/agent/plan` — tworzy ograniczony plan agenta bez wykonywania
  narzędzi. Wykonanie wymaga osobnego, jawnie skonfigurowanego runtime adaptera.
- `POST /v1/ai/agent/chat` — wykonuje rzeczywiste żądanie chat-completions przez
  zarejestrowanego provider; wywołania narzędzi są wyłączone, dopóki nie zostanie
  dodana jawna allowlista i audyt MCP.

## Knowledge and Graph

`source_repository` przechowuje odwołanie do katalogu dostawców/modeli Knowledge
and Graph. To metadane pochodzenia, nie zaufanie do dowolnego kodu. Import źródła
może aktywować wyłącznie jawnie zarejestrowane modele, a routing wymaga statusu
`READY` i formatu `GGUF`.

## Sekrety i granice

Przed rejestracją providerów ustaw `AI_CREDENTIALS_ENCRYPTION_KEY` jako URL-safe
Base64 dekodujące się dokładnie do 32 bajtów. Nie podawaj kluczy przez `VITE_*`.
Frontend przekazuje klucz tylko w żądaniu TLS; backend nie zwraca go ponownie.

Pobieranie nie uruchamia modelu. Brak `llama.cpp`, Ollama, vLLM lub innego
zweryfikowanego runtime oznacza `dispatchable=false`; system nie udaje inferencji.

## Migracja

Na istniejącej bazie po backupie:

```bash
docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < db/migrations/0013_ai_model_control_plane.sql
```

Nowa instalacja otrzymuje tabele również z `db/init.sql`.
