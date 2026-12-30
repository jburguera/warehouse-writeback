# Decisiones

Por qué el proyecto funciona como funciona. Cada regla tiene un motivo; si el motivo deja de valer, la regla se puede cambiar.

## Tabla de reglas del robot

| Situación | Qué hace | Por qué |
|---|---|---|
| El `GET` inicial responde 404 | `failed`, motivo `not_found`, sin reintentar | El registro ya no existe: repetir no lo va a traer de vuelta |
| El `GET` inicial responde 429 o 5xx | Vuelve a la cola con la misma espera que un `PUT`; al quinto fallo, `failed` con `retries_exhausted`. Los intentos de `GET` y `PUT` suman en el mismo contador y cada `GET` fallido deja una fila `get` en la auditoría | Un fallo pasajero del destino no debe cerrar el cambio para siempre |
| El `GET` inicial responde otro 4xx | `failed` con el código, sin reintentar, con una fila `get` en la auditoría | La misma petición recibiría la misma respuesta |
| El registro vivo ya tiene todos los valores nuevos | `done` sin `PUT`, con una fila `skip_already_applied` en la auditoría. No cuenta en `fields_written` ni en `put_attempts` | Un `PUT` que se guardó pero cuya respuesta se perdió no debe acabar como conflicto en el reintento |
| Algún campo vivo no coincide con su `before` | `conflict`, sin escribir | Una persona lo cambió después de la exportación (ver más abajo) |
| El campo distinto es protegido (`nif`) | No se escribe; sale en `protected_differences` | Un dato fiscal no se corrige por una regla automática |
| El `PUT` responde 429 o 5xx | Vuelve a la cola: espera `Retry-After` si lo hay; si no, 10, 20, 40 y 80 s; al quinto fallo, `failed` | Son errores pasajeros: esperar suele bastar, pero no para siempre |
| El `PUT` responde otro 4xx | `failed` con el código, sin reintentar | La misma petición recibiría la misma respuesta |
| El `PUT` responde 2xx y al volver a leer coincide | `done` | Ahora sí consta que el dato está guardado |
| El `PUT` responde 2xx y al volver a leer no coincide | `verification_failed`, sin reintentar | Ver más abajo |
| El `PUT` responde 2xx y el `GET` de comprobación responde 429 o 5xx | Vuelve a la cola con la misma espera y el mismo contador que el resto, y deja una fila `get` en la auditoría. En el reintento, el `GET` inicial encuentra los valores nuevos y lo cierra como `done` con `skip_already_applied`, sin otro `PUT` | Un fallo pasajero al comprobar no dice que el dato no esté: hay que volver a mirar, no avisar a una persona |
| Más de 60 peticiones en un minuto a un sistema | Espera a que se libere la ventana | Es el límite que aguanta el destino; contar `GET` y `PUT` evita sorpresas |

La comparación con `before` y con `after` antes de escribir iguala el formato igual que `diff` (minúsculas en correo, solo cifras en teléfono, espacios simples en nombres), con la misma función de la base. La comprobación tras escribir, en cambio, exige el valor **exacto**: el robot escribió ese texto tal cual y debe leerlo tal cual.

## Por qué una cola en la base de datos y no llamadas directas

Llamar a la API desde la comparación sería más corto, pero si el proceso se cae a mitad no quedaría constancia de qué se mandó y qué no. Con la cola (*outbox*):

- primero se apunta el cambio y después se manda; si el robot se cae, el cambio sigue ahí;
- un cambio reclamado por un robot que se cayó vuelve a estar disponible cuando caduca su reclamación (5 minutos);
- los reintentos y las esperas son columnas (`attempts`, `next_attempt_at`), no estado en memoria;
- el ensayo y el informe leen lo mismo que el robot.

Se usa la misma base que la comparación (DuckDB) para no añadir otra pieza.

## Por qué la clave de idempotencia no lleva `before`

La clave es `sha256(sistema | registro | after)`. Si llevara `before`, el mismo cambio propuesto otra vez con el destino movido entre medias (por ejemplo, porque una persona cambió el correo a mano) tendría otra clave y se apuntaría de nuevo: se intentaría escribir encima de esa persona en la siguiente vuelta. Sin `before`, «dejar este registro con estos valores» es un único cambio, se proponga las veces que se proponga. La segunda comparación lo demuestra: encuentra las diferencias que siguen abiertas y no crea ningún cambio nuevo.

## Por qué no se reintenta tras una comprobación fallida

Si la API responde 200 y al volver a leer el dato no está, el problema no es pasajero: el destino acepta escrituras que no guarda. Reintentar solo repetiría el mismo engaño, y ocultaría un fallo que alguien tiene que mirar. Por eso queda en `verification_failed`, un estado final aparte, para que una persona lo revise.

## Por qué no se pisa un cambio de una persona

El almacén trabaja con la exportación de ayer. Si hoy el valor vivo ya no es el de ayer, alguien lo cambió a propósito y sabe algo que el almacén no sabe todavía (un correo nuevo, por ejemplo). Escribir encima borraría ese conocimiento. El robot lo marca como `conflict` y no escribe: la siguiente exportación llevará el dato nuevo al almacén y allí se decidirá cuál vale.

Un cambio solo de formato (mayúsculas, espacios, guiones en el teléfono) no es un cambio de la persona: se compara con el formato igualado y la escritura sigue adelante.

## Otras decisiones

- **Un campo vacío en la ficha no borra nada.** Solo se proponen valores que la ficha tiene; si le falta el teléfono, el del destino se queda como está.
- **Tablas de apoyo.** Además de `outbox` y `audit_log`, la base guarda `worker_runs` y `api_requests` (cada petición con su hora simulada), `diff_runs`, `diff_findings` y `diff_summary` (cada comparación y sus recuentos) y `dry_run_plan` (lo que haría cada ensayo). De ahí salen todas las cifras de `writeback report` sin escribir ninguna a mano.
- **La auditoría guarda huellas, no cuerpos.** Las peticiones y respuestas llevan datos personales; el registro guarda su sha256, que basta para demostrar qué se mandó sin copiarlos.
- **El plan del ensayo guarda la acción y el nombre de los campos, no los valores,** por el mismo motivo.
- **Reloj simulado.** Las esperas avanzan un reloj en vez de dormir: la demo entera tarda segundos y los tests comprueban las esperas al segundo.
- **Cada ejecución sigue el reloj donde lo dejó la anterior** y cuenta las peticiones de su último minuto, para no saltarse el límite de velocidad entre dos ejecuciones seguidas.

## Límites

- **Borrar la última fila de la auditoría no se detecta.** La cadena demuestra que cada fila sigue a la anterior, pero nada dice cuál debería ser la última. Si se borra la última fila (o las últimas), lo que queda sigue siendo una cadena válida. Detecta, eso sí, una fila cambiada, borrada en medio o fuera de orden. Tampoco detecta que alguien con permiso de escritura en la base reescriba la cadena entera recalculando las huellas, porque el cálculo no lleva ningún secreto. El remedio para las dos cosas es el mismo: guardar la última huella (y el número de filas) fuera de la base, en un sistema que el robot no pueda modificar, y compararla al verificar.
- **Un solo robot.** La reclamación por lotes con caducidad está pensada para varios, pero DuckDB admite un único proceso escribiendo; la concurrencia real no se ha probado.
- **Un cambio cerrado no vuelve solo a la cola.** La clave de idempotencia impide apuntar otra vez el mismo cambio, también si acabó en `failed` porque la API estuvo caída, o si se hizo y alguien lo deshizo después. La comparación sigue enseñando la diferencia, pero reabrir el cambio es una decisión manual y no hay orden para ello.
- **No hay herramienta para resolver** `conflict` ni `verification_failed`: quedan en la cola con su motivo.
- **Las APIs son simulaciones sencillas**, con fallos guionizados por registro: sin autenticación, sin tiempos de espera agotados, sin respuestas a medias.
- **La restricción de valores de `audit_log.action` se crea con la tabla:** una base creada antes de añadir una acción nueva conserva la lista antigua. La demo siempre empieza con base nueva.
