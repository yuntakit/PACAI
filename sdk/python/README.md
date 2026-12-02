# pacai (Python)

El SDK 0.4.0 admite PACAI 0.3 y 0.4. Por defecto usa el protocolo 0.3.
Requiere Python ≥ 3.11 y usa `jsonschema` para validar.

| Módulo | Qué hace |
|---|---|
| `pacai.types` | `TypedDict` del sobre y de cada payload, y tablas: emisor, perfil y códigos de error. |
| `pacai.builder` | `MessageBuilder`: rellena el sobre, lleva `seq` e inventa ids. |
| `pacai.jcs` | `canonicalize` (JCS, RFC 8785) y `digest` para aprobaciones. |
| `pacai.schema` | `validate` / `is_valid` contra el esquema empaquetado. |
| `pacai.stdio` | `StdioTransport`, `encode`, `decode` y `read_messages` (JSONL). |
| `pacai.session` | `Session`: las reglas de sesión que usa `conformance/verificar.py`. |

Uso y pruebas: ver el README de la raíz del repositorio.


## Avisos de PACAI 0.4

El [perfil `notifications`](../../spec/PACAI-0.4.md) está disponible en la versión 0.4 del protocolo.
Para una sesión solo 0.4, crea ambos constructores con `version="0.4"` y ofrece
`profiles=["notifications"]` en ambos saludos. Para negociación con 0.3, empieza con constructores
predeterminados y ofrece `versions=["0.4", "0.3"]` donde corresponda. Tras seleccionar 0.4, usa
constructores 0.4 conservando sesión y secuencia con `start_seq`.

Después de negociar el perfil, el agente puede crear el aviso con
`agent.notification("n_00000001", "Precios actualizados", "La papa bajó de precio.")`.
El cliente crea el acuse con `client.notification_ack(aviso, "delivered")` y puede responder con
`client.input("Dame el detalle", in_reply_to_notification="n_00000001")`.
El agente retira el aviso con `agent.notification_withdrawn("n_00000001", "handled_elsewhere")`.

`Session` comprueba negociación, acuses, caducidad y retiro en una sesión. El servidor coordina
la persistencia y las entregas entre sesiones.
