# Cómo funciona, en una página

## La situación

Ciclos Ejemplo, una empresa inventada, tiene en su almacén de datos una ficha limpia de cada cliente. Su programa de facturación y su tienda online, en cambio, siguen con datos viejos: el correo antiguo, el teléfono mal escrito, un apellido a medias. Este proyecto lleva las correcciones de la ficha a esos dos sistemas.

## Los cuatro pasos

**1. Comparar.** Cada noche, cada sistema manda al almacén una copia de sus datos (la *exportación*). Se compara con la ficha limpia campo a campo. Antes se iguala el formato, para que `ANA@correo.example` y `ana@correo.example` no cuenten como distintos. Cada registro con diferencias da **un** cambio, con lo que hay ahora y lo que debería haber.

**2. Apuntar en la cola.** Los cambios no se mandan en el momento: se apuntan en una lista dentro de la base de datos, la *cola de salida*. Cada cambio lleva una huella de lo que pide, así que apuntarlo dos veces no lo duplica. Si el proceso se cae, la lista sigue ahí.

**3. Mandar con cuidado.** Un robot va sacando cambios de la lista, de 50 en 50. Con cada uno:

- **Mira** cómo está el registro ahora mismo en el sistema.
- **Si ya tiene el valor nuevo,** lo da por hecho sin escribir.
- **Si alguien lo ha tocado** desde la exportación, no escribe: puede que esa persona sepa algo que el almacén no sabe. Lo marca como *conflicto*.
- **Si todo cuadra, escribe** solo los campos que cambian.
- **Vuelve a leer** para confirmar que se guardó. Si la respuesta fue «guardado» pero el dato no está, lo deja para que lo mire una persona.

Si el sistema dice «ahora no puedo» (errores 429 o 500), el robot espera y lo vuelve a intentar más tarde: lo que le pidan, o 10, 20, 40 y 80 segundos. Al quinto fallo se rinde. Nunca hace más de 60 peticiones por minuto a cada sistema. El NIF nunca se escribe: si difiere, solo sale en el informe.

**4. Dejar rastro.** Cada intento queda en un registro de auditoría. Cada fila lleva una huella de la anterior, como los eslabones de una cadena: si alguien cambia una fila, la cadena se rompe en ese punto y `writeback verify-audit` dice dónde. No se guardan los datos personales, solo sus huellas.

## El ensayo

`writeback run --dry-run` hace los dos primeros pasos del robot (mirar y comprobar) y escribe en un fichero lo que haría. No escribe nada en los sistemas ni cambia la cola. Sirve para ver el efecto antes de lanzarlo de verdad.

## La segunda vuelta

Tras la ejecución, la demo exporta el estado de hoy de los dos sistemas y vuelve a comparar. Las únicas diferencias que quedan son las que necesitan a una persona: conflictos, escrituras que no se guardaron, errores que no se arreglaron y registros borrados. Ninguna crea un cambio nuevo, porque cada una ya tiene el suyo en la cola. Y la segunda ejecución no manda nada.

## Todo es de mentira, a propósito

Las personas, los datos y los dos sistemas son inventados y corren dentro del propio programa. Los fallos (errores, límites de velocidad, registros borrados, escrituras que no se guardan) están preparados registro a registro, para que el resultado se pueda comprobar con cifras exactas. Un reloj simulado hace que las esperas no tarden: la demo entera dura segundos.
