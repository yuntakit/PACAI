# PACAI 0.4 · avisos

Versión del protocolo: 0.4. Forma parte de PACAI 0.4.0. Amplía [PACAI 0.3](PACAI-0.3.md) con el perfil opcional
`notifications`. El núcleo, los transportes y el resto de perfiles de la 0.3 se aplican salvo lo
indicado aquí. El [esquema 0.4](../schema/pacai-0.4.schema.json) describe los mensajes de esta versión.

## Negociación

Una implementación puede admitir ambas versiones. Para hablar con pares 0.3, los primeros `hello`
pueden usar el sobre 0.3 y anunciar `versions: ["0.4", "0.3"]`. Se elige la primera versión común
en el orden del cliente. `session_started` y los mensajes posteriores usan la versión elegida en
el sobre, también al reanudar. Una entrada encadenada debe usar la versión que se termine
negociando. Si el cliente ofrece varias versiones, puede esperar a `session_started` antes de
enviar entradas. Una respuesta a un aviso siempre espera a `session_started`.

El perfil `notifications` requiere la versión 0.4 y que ambos lados lo anuncien. Para pares con
0.3 solamente, cada `hello` en un sobre 0.3 puede anunciar `notifications` como capacidad 0.4.
El perfil queda fuera de la intersección activa si la versión elegida es 0.3.

## Mensajes

| Tipo | Emisor | Campos requeridos en el payload |
|---|---|---|
| `notification` | Agente | `notification_id`, `title`, `blocks` |
| `notification_ack` | Cliente | `notification_id`, `status` |
| `notification_withdrawn` | Agente | `notification_id`, `reason` |

- **Identidad.** `notification_id` es estable entre sesiones y dispositivos y tiene al menos ocho
  caracteres. El `id` del sobre identifica cada mensaje de entrega.
- **Entrega.** `title` tiene entre 1 y 120 caracteres en una sola línea. `blocks` usa los bloques del
  núcleo. El aviso admite `priority` (`low`, `normal` por defecto, `high`), `topic`,
  `expects_reply` (por defecto `false`), `expires` y `run_id`. Con `run_id` debe pertenecer a
  una ejecución activa. Sin él puede llegar con la sesión inactiva, una vez iniciado el diálogo.
  Un aviso jamás concede permisos ni ejecuta herramientas.
- **Acuse.** `reply_to` señala la entrega que se acusa y el `notification_id` debe coincidir. Los
  estados son `delivered`, `presented` y `dismissed`, en ese orden y a lo sumo una vez por sesión
  e id de aviso. Se puede pasar de `delivered` directamente a `dismissed`. Un acuse sin aviso
  correspondiente produce `unknown_notification`. Reenviar un aviso con el mismo id no reinicia
  los acuses de la sesión ni hace que se presente dos veces.
- **Respuesta.** El cliente puede enviar un `input` de modo `new_run` con
  `in_reply_to_notification` igual al id del aviso recibido. Un id desconocido produce
  `unknown_notification`. El agente abre y cierra esa ejecución como cualquier otra.
- **Caducidad y retiro.** `expires` es posterior al `time` de la entrega. El cliente no presenta
  el aviso a partir de ese instante. El agente puede retirarlo con `handled_elsewhere`,
  `expired`, `superseded` o un motivo de extensión con espacio de nombres. El cliente retira
  la presentación y los acuses válidos que se crucen con el retiro se ignoran.

## Un usuario, varias sesiones

La autenticación fuera de banda vincula las sesiones de un mismo usuario. Cada dispositivo
mantiene su propio `seq`, sus ejecuciones y sus aprobaciones. Puede declarar
`render.notifications` en el saludo y publicar `/client/active` con `shared_state`.

La aplicación conserva los avisos pendientes, deduplica por `notification_id` y entrega los
vigentes al iniciar o reanudar una sesión. Puede sustituir un aviso pendiente por tema y
retirarlo cuando el usuario lo presente o descarte en otro dispositivo. El servidor decide
dónde entregar. Si usa notificaciones del sistema, solo envía `title` y `notification_id`.
El título debe estar libre de secretos y datos personales de terceros. El dispositivo
recoge los bloques completos por PACAI al abrirse.

Los SDK ofrecen mensajes y utilidades de codificación, y el SDK Python valida la sesión.
La persistencia, las notificaciones del sistema y el reparto entre dispositivos pertenecen
a la implementación del servidor. Varias apps en una misma sesión siguen en diseño.
