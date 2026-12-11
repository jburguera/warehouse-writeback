# Resultados

> Fichero generado por `scripts/write_results.py` a partir de `build/writeback.duckdb` tras `make demo`. No se edita a mano: `make all` lo vuelve a escribir.

Datos sintéticos (semilla 20261203) y APIs simuladas. *Facturación* es el sistema `erp` y *Tienda* el sistema `webshop`.

## Cifras

La columna *Cuadra* compara cada cifra con `tests/expected_figures.csv`.

<!-- results:start -->
| Cifra | Facturación | Tienda | Total | Cuadra |
|---|---|---|---|---|
| `target_records` | 440 | 440 | 880 | ✓ |
| `intents_created` | 130 | 130 | 260 | ✓ |
| `protected_differences` | 10 | 0 | 10 | ✓ |
| `dry_run_planned` | 130 | 130 | 260 | ✓ |
| `dry_run_puts` | 0 | 0 | 0 | ✓ |
| `status_done` | 115 | 115 | 230 | ✓ |
| `status_failed_not_found` | 5 | 5 | 10 | ✓ |
| `status_failed_retries_exhausted` | 3 | 3 | 6 | ✓ |
| `status_verification_failed` | 2 | 2 | 4 | ✓ |
| `status_conflict` | 5 | 5 | 10 | ✓ |
| `fields_written` | 145 | 145 | 290 | ✓ |
| `put_attempts` | 147 | 147 | 294 | ✓ |
| `audit_rows` | 157 | 157 | 314 | ✓ |
| `second_diff_open_differences` | 10 | 10 | 20 | ✓ |
| `second_diff_missing_in_target` | 5 | 5 | 10 | ✓ |
| `second_diff_new_intents` | 0 | 0 | 0 | ✓ |
| `second_run_puts` | 0 | 0 | 0 | ✓ |
| `max_requests_per_minute` | 60 | 60 | — | ✓ |
<!-- results:end -->

## Estado final de cada cambio en la cola

| Estado | Motivo | Facturación | Tienda | Total |
|---|---|---|---|---|
| `conflict` | `changed_in_target:email` | 5 | 5 | 10 |
| `done` | — | 115 | 115 | 230 |
| `failed` | `not_found` | 5 | 5 | 10 |
| `failed` | `retries_exhausted` | 3 | 3 | 6 |
| `verification_failed` | `read_back_mismatch` | 2 | 2 | 4 |

## Registro de auditoría

| Acción | Resultado | Facturación | Tienda | Total |
|---|---|---|---|---|
| `put` | `done` | 115 | 115 | 230 |
| `put` | `retries_exhausted` | 3 | 3 | 6 |
| `put` | `retry_scheduled` | 27 | 27 | 54 |
| `put` | `verification_failed` | 2 | 2 | 4 |
| `skip_conflict` | `conflict` | 5 | 5 | 10 |
| `skip_not_found` | `not_found` | 5 | 5 | 10 |

Comprobación de la cadena (`writeback verify-audit`): la cadena de 314 filas está intacta.
