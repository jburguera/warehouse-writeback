# warehouse-writeback

*[English version](README.en.md)*

> **Aviso:** proyecto de demostración. Todos los datos son sintéticos, generados con semilla por este repositorio, y los dos sistemas de destino son simulaciones que corren dentro del propio proceso. Ninguna persona, empresa ni API es real, y ninguna petición sale a la red.

**Qué hace:** lleva las correcciones de la ficha limpia de cada cliente, que está en el almacén de datos, a los sistemas que se usan a diario (facturación y tienda online), sin pisar el trabajo de nadie y dejando rastro de todo. A esto se le llama escritura de vuelta o *reverse ETL*.

**Tecnologías:** Python, DuckDB, SQL, httpx, pytest y GitHub Actions.

**Qué demuestra:** cola de salida (*outbox*) sin duplicados, reintentos con espera creciente, límite de peticiones, detección de conflictos, ensayo previo y auditoría encadenada.

## El problema

El almacén ya tiene una ficha limpia de cada persona: correo bueno, teléfono bien escrito, apellidos completos. Pero los sistemas del día a día siguen con los datos viejos. Copiar la ficha encima sin más es peligroso:

- la API de destino falla a veces, limita la velocidad o dice que guardó algo que no guardó;
- el almacén trabaja con una exportación de ayer, y desde entonces alguien puede haber cambiado el registro a mano;
- si el proceso se cae a mitad, no puede ni perder cambios ni mandarlos dos veces;
- y después hay que poder demostrar qué se escribió, cuándo y con qué respuesta.

## El recorrido de un cambio

```mermaid
flowchart TD
    A[Ficha limpia] --> C{Comparar con la<br/>exportación de ayer}
    B[Exportación de ayer] --> C
    C -->|sin diferencias| Z[Nada que hacer]
    C -->|campo protegido distinto| P[Solo al informe]
    C -->|diferencias| Q[(Cola de salida<br/>una fila por registro)]
    Q --> G[GET: leer el registro vivo]
    G -->|404| F1[failed: not_found]
    G -->|429 / 5xx| R[Reintentar más tarde]
    G -->|ya tiene el valor nuevo| D[done sin escribir]
    G -->|alguien lo cambió| K[conflict: no se pisa]
    G -->|como en la exportación| W[PUT: solo los campos que cambian]
    W -->|429 / 5xx| R
    R -->|quinto fallo| F2[failed: retries_exhausted]
    R -->|espera cumplida| G
    W -->|otro 4xx| F3[failed: http_código]
    W -->|2xx| V[GET: volver a leer]
    V -->|coincide| D2[done]
    V -->|no coincide| VF[verification_failed:<br/>lo revisa una persona]
```

Cada intento queda en un registro de auditoría encadenado por huellas (sha256): si alguien retoca una fila, `writeback verify-audit` dice cuál.

Más detalle en [docs/como_funciona.md](docs/como_funciona.md) (una página, sin jerga) y en [docs/decisions.md](docs/decisions.md) (por qué cada regla).

## Cómo ejecutarlo

Hace falta Python 3.11 o superior y `make`. No hace falta ninguna cuenta ni conexión.

```bash
make setup    # entorno virtual con las versiones fijadas
make all      # datos, tests, demo completa y docs/results.md
```

`make demo` cuenta la historia entera sobre una base nueva:

| Paso | Orden | Qué pasa |
|---|---|---|
| 1 | `writeback diff` | Compara la ficha con la exportación de ayer y pone los cambios en la cola |
| 2 | `writeback run --dry-run` | Ensayo: lee y comprueba, pero no escribe nada. Deja `build/dry_run_plan.csv` |
| 3 | `writeback run` | Vacía la cola contra las dos APIs simuladas |
| 4 | `writeback export-live` | Exporta el estado vivo de hoy con el formato de la exportación de ayer |
| 5 | `writeback diff --exports build/exports` | Segunda comparación: solo quedan los casos que necesitan a una persona |
| 6 | `writeback run` | Segunda ejecución: no hay nada nuevo que mandar |
| 7 | `writeback verify-audit` | Recorre la cadena de auditoría |
| 8 | `writeback report` | Todas las cifras |

Otras órdenes: `make data` (vuelve a generar `data/`), `make test` (pytest), `make clean` (borra `build/`).

## Resultados

De 260 cambios que había que hacer, 230 se escriben y se comprueban. Los otros 30 quedan apartados, cada uno con su motivo, y una segunda ejecución no escribe nada.

Salen de [docs/results.md](docs/results.md), que escribe un script desde la base tras la demo. Facturación es el sistema `erp` y tienda, `webshop`. La última columna compara con las cifras esperadas del diseño.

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

Cómo leer la tabla:

- `intents_created` es el número de cambios que hay que hacer; `status_done`, los que se escribieron y se comprobaron.
- El resto se queda sin escribir o sin dar por bueno, cada uno con su motivo:
  - `status_conflict`: alguien cambió el dato a mano y no se pisa.
  - `status_failed_not_found`: el registro se borró en el destino.
  - `status_failed_retries_exhausted`: el error no se arregló en 5 intentos.
  - `status_verification_failed`: la API dijo que guardó el dato y no lo guardó.
- `protected_differences`: el NIF difiere, pero nunca se escribe.
- `dry_run_puts` y `second_run_puts` a cero: el ensayo no escribe nada, y la segunda vuelta tampoco, porque no queda ningún cambio nuevo que mandar.

## Los tres proyectos

Forman una serie sobre la misma empresa inventada, Ciclos Ejemplo. Cada uno trae sus propios datos sintéticos y funciona solo, sin necesitar a los otros.

| | Proyecto | Qué hace |
|---|---|---|
| 1 | [customer-identity-resolution](https://github.com/jburguera/customer-identity-resolution) | Une las cuentas repetidas y crea una ficha por persona |
| 2 | **warehouse-writeback** (este proyecto) | Devuelve los datos corregidos a los sistemas de origen |
| 3 | [customer-360-page](https://github.com/jburguera/customer-360-page) | Enseña la ficha de cada cliente, si los datos de la noche son fiables |

## Límites

- **La auditoría no tiene ancla externa.** Detecta una fila cambiada, borrada en medio o fuera de orden, pero **no que se borre la última fila** (ni las últimas): lo que queda sigue siendo una cadena válida. Tampoco detecta que alguien con acceso a la base reescriba la cadena entera recalculando las huellas. Para eso habría que guardar la última huella fuera de la base, en otro sistema.
- **Un solo robot.** La reclamación por lotes con caducidad está pensada para varios robots, pero DuckDB admite un solo proceso escribiendo y no se ha probado con concurrencia real.
- **Lo que necesita a una persona se queda ahí.** `conflict` y `verification_failed` se dejan para que los revise alguien. No hay herramienta para resolverlos.
- **Un cambio cerrado no vuelve solo a la cola,** tampoco el que falló porque la API estuvo caída. La comparación siguiente enseña la diferencia, pero no la vuelve a mandar.
- **Las APIs son simulaciones sencillas:** sin autenticación, sin tiempos de espera agotados y con fallos guionizados por registro.
- **El límite de 60 peticiones por minuto** se aplica dentro de un proceso, con el reloj simulado.

## Estructura

```
writeback/   paquete: diff, cola, robot, auditoría, exportación, informe y CLI
generator/   datos sintéticos y escenarios
sql/         consultas de comparación e informe
data/        ficha limpia, exportaciones y estado inicial de los destinos
tests/       pytest y cifras esperadas
scripts/     escritura de docs/results.md
docs/        decisiones, cómo funciona y resultados
```
