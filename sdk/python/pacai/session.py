"""Reglas de sesión de PACAI: lo que el esquema no puede ver.

``Session`` sigue una sesión mensaje a mensaje, tal como la ve un extremo, y
anota cada infracción. Es la misma lógica que usa ``conformance/verificar.py``.

    s = Session()
    for m in mensajes:
        s.feed(m)          # devuelve los problemas de ese mensaje
    s.finish()             # comprobaciones de final de sesión
    s.problems             # todos los problemas, con la línea
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from .jcs import digest
from .schema import validate
from .types import NOTIFICATIONS_VERSION, PROFILE_OF, RUN_SCOPED, SUPPORTED_VERSIONS

__all__ = ['Session', 'RunInfo', 'ApprovalInfo']

# Respuestas cuyo reply_to debe apuntar a un tipo concreto del otro lado.
_ANSWERS = {'session_started': 'hello', 'approval_result': 'approval_request', 'snapshot': 'hello',
            'notification_ack': 'notification'}
# Tipos que se pueden enviar antes de que la sesión empiece.
_BEFORE_START = {'hello', 'session_started', 'error', 'close', 'heartbeat'}
# Trabajo nuevo que una ejecución en cierre ya no admite (§4.2).
_NEW_WORK = {'message_start', 'message_delta', 'tool_start', 'approval_request', 'expression', 'notification'}


_VALID_BEFORE_HANDLING = {'hello', 'session_started', 'notification', 'notification_ack', 'notification_withdrawn'}
_ACK_PREVIOUS = {'delivered': {None}, 'presented': {'delivered'}, 'dismissed': {'delivered', 'presented'}}


def _instant(texto: Any) -> Any:
    """Convierte un instante ISO 8601 en datetime; si no puede, devuelve el texto."""
    try:
        return datetime.fromisoformat(str(texto).replace('Z', '+00:00'))
    except ValueError:
        return str(texto)


def _before(a: Any, b: Any) -> bool:
    x, y = _instant(a), _instant(b)
    if type(x) is not type(y):
        x, y = str(a), str(b)
    return x < y


@dataclass
class RunInfo:
    run_id: str
    parent_run_id: str | None = None
    tool_call_id: str | None = None
    active: bool = True
    closing: bool = False           # tras un cancelled del agente (§4.2)
    outcome: str | None = None
    children: set[str] = field(default_factory=set)
    open_tools: set[str] = field(default_factory=set)


@dataclass
class ApprovalInfo:
    request: Mapping[str, Any]
    state: str = 'pending'          # pending, approved, denied, expired, cancelled
    scope: str | None = None


class Session:
    """Sigue una sesión y comprueba sus reglas (§2, §4, §6, §7, §8)."""

    def __init__(self, validate_schema: bool = True):
        self.validate_schema = validate_schema
        self.problems: list[str] = []
        self.seen: dict[str, Mapping[str, Any]] = {}
        self.seq = {'agent': 0, 'client': 0}
        self.profiles: set[str] = set()
        self.extensions: set[str] = set()
        self.started = False
        self.closed: set[str] = set()
        self.runs: dict[str, RunInfo] = {}
        self.tools: dict[str, Mapping[str, Any]] = {}
        self.tool_run: dict[str, str] = {}
        self.ended_tools: set[str] = set()
        self.messages: dict[str, str] = {}
        self.ended_messages: set[str] = set()
        self.approvals: dict[str, ApprovalInfo] = {}
        self.approvals_by_tool: dict[str, list[str]] = {}
        self.inputs: set[str] = set()
        self._notifications: dict[str, str | None] = {}
        self._notification_deliveries: dict[str, Mapping[str, Any]] = {}
        self.client_tools: set[str] = set()
        self.cancelled_client_tools: set[str] = set()   # el agente las canceló (§4.4)
        self.client_ended_tools: set[str] = set()       # el cliente envió su tool_end
        self._hellos: dict[str, tuple[str, Mapping[str, Any]]] = {}
        self._version: str | None = None
        self._pipelined: list[tuple[str, str, str]] = []  # (dónde, tipo, versión) antes de session_started
        self._resume_hello: str | None = None
        self._needs_snapshot = False
        self._count = 0

    # -- consultas ---------------------------------------------------------
    @property
    def active_runs(self) -> list[str]:
        return [r for r, i in self.runs.items() if i.active]

    @property
    def active_root_run(self) -> str | None:
        return next((r for r, i in self.runs.items() if i.active and i.parent_run_id is None), None)

    def authorized_by_session(self, name: str, arguments: Any) -> str | None:
        """Id de una aprobación con alcance ``session`` que cubre esta llamada exacta."""
        d = digest(arguments)
        for aid, a in self.approvals.items():
            if a.state == 'approved' and a.scope == 'session' and a.request.get('name') == name \
                    and a.request.get('digest') == d:
                return aid
        return None

    # -- entrada principal -------------------------------------------------
    def feed(self, m: Mapping[str, Any]) -> list[str]:
        """Procesa un mensaje y devuelve los problemas que encuentra en él."""
        self._count += 1
        donde = f'línea {self._count} ({m.get("type")})'
        nuevos: list[str] = []

        def fallo(texto: str) -> None:
            nuevos.append(f'{donde}: {texto}')

        mid = m.get('id')
        if mid in self.seen:
            if self.seen[mid] == m:
                return []  # retransmisión: se descarta (§2)
            fallo('id repetido con otro contenido')
            self.problems += nuevos
            return nuevos
        if self.validate_schema:
            nuevos += [f'{donde}: {e}' for e in validate(m)]
        t, emisor, ref = m.get('type'), m.get('sender'), m.get('reply_to')
        p = m.get('payload') if isinstance(m.get('payload'), dict) else {}

        if self.started and m.get('pacai') != self._version:
            fallo('el sobre cambia la versión negociada')
            self.problems += nuevos
            return nuevos
        if emisor in self.closed:
            fallo('mensaje tras close de ese mismo emisor')
        if self._needs_snapshot and emisor == 'agent' and t != 'session_started':
            if t != 'snapshot':
                fallo('salto de seq sin snapshot')
            self._needs_snapshot = False
        self._check_seq(m, t, emisor, p, fallo)
        self._check_reply(t, emisor, ref, p, fallo)
        self.seen[mid] = m

        encadenado = False
        if not self.started and t not in _BEFORE_START:
            if emisor == 'client' and 'client' in self._hellos:
                encadenado = True  # pipelining tras el hello del cliente (§4.1)
                self._pipelined.append((donde, str(t), m.get('pacai')))
            elif emisor == 'client':
                fallo(f'{t} antes del hello del cliente')
            else:
                fallo(f'{t} antes de session_started')
        if not encadenado:
            for texto in self._negotiation(t):
                fallo(texto)
        if emisor == 'agent' and t in RUN_SCOPED and 'run_id' in p:
            info = self.runs.get(p['run_id'])
            if info is None or not info.active:
                fallo(f'run_id {p["run_id"]} no es una ejecución activa')
        if emisor == 'agent' and t in _NEW_WORK:
            rid = p.get('run_id') if 'run_id' in p else self.messages.get(p.get('message_id'))
            if rid in self.runs and self.runs[rid].closing:
                fallo(f'{t} en la ejecución {rid}, que se está cerrando')

        empezada = self.started
        manejador = getattr(self, '_on_' + str(t), None)
        if manejador is not None and '.' not in str(t) and (t not in _VALID_BEFORE_HANDLING or not nuevos):
            manejador(m, p, emisor, ref, fallo)
        if self.started and not empezada:
            # Lo encadenado se juzga con lo que se negoció (§4.1).
            for lugar, tipo, version in self._pipelined:
                if version != self._version:
                    nuevos.append(f'{lugar}: el mensaje encadenado no usa la versión negociada')
                nuevos += [f'{lugar}: {texto}' for texto in self._negotiation(tipo)]
            self._pipelined = []
        self.problems += nuevos
        return nuevos

    def _negotiation(self, t) -> list[str]:
        if t in PROFILE_OF and PROFILE_OF[t] not in self.profiles:
            return [f'perfil {PROFILE_OF[t]} no negociado']
        if t and '.' in str(t) and str(t).split('.')[0] not in self.extensions:
            return [f'extensión {str(t).split(".")[0]} no negociada']
        return []

    def finish(self) -> list[str]:
        """Comprobaciones de final de sesión. Devuelve los problemas nuevos."""
        nuevos = []
        if self.active_runs:
            nuevos.append(f'ejecuciones sin run_finished: {sorted(self.active_runs)}')
        if self._needs_snapshot:
            nuevos.append('salto de seq sin snapshot')
        self.problems += nuevos
        return nuevos

    @classmethod
    def check(cls, messages, validate_schema: bool = True) -> list[str]:
        """Verifica una sesión completa y devuelve todos sus problemas."""
        s = cls(validate_schema)
        for m in messages:
            s.feed(m)
        s.finish()
        return s.problems

    # -- sobre -------------------------------------------------------------
    def _check_seq(self, m, t, emisor, p, fallo):
        if emisor not in self.seq or not isinstance(m.get('seq'), int):
            return
        s, esperado = m['seq'], self.seq[emisor] + 1
        if s != esperado:
            # Al reanudar sin reenvío, el agente salta seq y lo explica con snapshot (§6).
            if t == 'session_started' and p.get('resumed') and emisor == 'agent' and s > esperado \
                    and self._resume_hello:
                self._needs_snapshot = True
            else:
                fallo(f'seq {s} tras {self.seq[emisor]} del mismo emisor')
        self.seq[emisor] = s

    def _check_reply(self, t, emisor, ref, p, fallo):
        if ref is None:
            return
        previo = self.seen.get(ref)
        propio_permitido = t == 'approval_result' and p.get('decision') in ('expired', 'cancelled')
        if previo is None:
            fallo('reply_to a un mensaje inexistente')
        elif previo.get('sender') == emisor and not propio_permitido:
            fallo('responde a un mensaje propio')
        elif t in _ANSWERS and previo.get('type') != _ANSWERS[t]:
            fallo(f'responde a un {previo.get("type")}')

    # -- negociación (§4.1, §6) --------------------------------------------
    def _on_hello(self, m, p, emisor, ref, fallo):
        if not self.started:
            if emisor in self._hellos:
                fallo(f'hello repetido de {emisor} antes de session_started')
                return
            if 'resume_after_seq' in p:
                fallo('resume_after_seq en el hello de una sesión nueva')
                return
            self._hellos[emisor] = (m['id'], p)
        elif emisor == 'agent':
            fallo('el agente repite hello; al reanudar solo contesta con session_started')
            return
        elif 'resume_after_seq' not in p:
            fallo('hello repetido sin resume_after_seq')
            return
        else:
            self._resume_hello = m['id']
        if emisor == 'client':
            self.client_tools |= {h.get('name') for h in p.get('client_tools', []) if isinstance(h, dict)}

    def _on_session_started(self, m, p, emisor, ref, fallo):
        perfiles, ext = set(p.get('profiles', [])), set(p.get('extensions', []))
        if not self.started:
            if p.get('resumed'):
                fallo('resumed en una sesión que no había empezado')
                return
            if 'client' not in self._hellos or 'agent' not in self._hellos:
                fallo('session_started requiere el hello del cliente y del agente')
                return
            client_id, cliente = self._hellos['client']
            _, agente = self._hellos['agent']
            if emisor != 'agent' or ref != client_id:
                fallo('session_started debe responder al hello del cliente')
                return
            comunes = [v for v in cliente.get('versions', []) if v in agente.get('versions', [])]
            if not comunes:
                fallo('session_started sin versión común')
                return
            if p.get('version') != comunes[0]:
                fallo('session_started no elige la primera versión común')
                return
            if comunes[0] not in SUPPORTED_VERSIONS or m.get('pacai') != comunes[0]:
                fallo('session_started no usa la versión negociada en el sobre')
                return
            perfiles_comunes = set(cliente.get('profiles', [])) & set(agente.get('profiles', []))
            if comunes[0] != NOTIFICATIONS_VERSION:
                perfiles_comunes.discard('notifications')
            if perfiles != perfiles_comunes or ext != set(cliente.get('extensions', [])) & set(agente.get('extensions', [])):
                fallo('session_started debe anunciar la intersección de perfiles y extensiones')
                return
            self._version = comunes[0]
            self.profiles, self.extensions, self.started = perfiles, ext, True
            return
        if not p.get('resumed'):
            fallo('session_started repetido sin resumed')
        elif ref != self._resume_hello:
            fallo('la reanudación no contesta al hello de reanudación')
        if p.get('version') != self._version:
            fallo('la reanudación cambia la versión negociada')
        if perfiles != self.profiles or ext != self.extensions:
            fallo('la reanudación cambia perfiles o extensiones')

    # -- ejecuciones y subejecuciones (§4.2, §4.9) ------------------------
    def _on_input(self, m, p, emisor, ref, fallo):
        if 'in_reply_to_notification' in p:
            if 'notifications' not in self.profiles:
                fallo('perfil notifications no negociado')
                return
            if p.get('mode', 'new_run') != 'new_run':
                fallo('una respuesta a un aviso requiere new_run')
                return
            if p['in_reply_to_notification'] not in self._notifications:
                fallo('unknown_notification: respuesta a un aviso desconocido')
                return
        self.inputs.add(m['id'])

    # -- avisos (PACAI 0.4) ------------------------------------------------
    def _on_notification(self, m, p, emisor, ref, fallo):
        expires = p.get('expires')
        if expires is not None:
            sent, deadline = _instant(m['time']), _instant(expires)
            if not isinstance(sent, datetime) or not isinstance(deadline, datetime) \
                    or sent.tzinfo is None or deadline.tzinfo is None or deadline <= sent:
                fallo('expires del aviso debe ser posterior a time y tener zona horaria')
                return
        notification_id = p['notification_id']
        if self._notifications.get(notification_id) == 'withdrawn':
            fallo('se vuelve a entregar un aviso retirado')
            return
        self._notifications.setdefault(notification_id, None)
        self._notification_deliveries[m['id']] = p

    def _on_notification_ack(self, m, p, emisor, ref, fallo):
        notification_id, status = p['notification_id'], p['status']
        notice = self._notification_deliveries.get(ref, {})
        if notification_id not in self._notifications or notice.get('notification_id') != notification_id:
            fallo('unknown_notification: el acuse no corresponde a ese aviso')
            return
        previous = self._notifications[notification_id]
        if previous == 'withdrawn':
            return  # El retiro pudo cruzarse con el acuse.
        if previous not in _ACK_PREVIOUS.get(status, ()):
            fallo('acuse de aviso repetido o fuera de orden')
            return
        expires = notice.get('expires')
        if status == 'presented' and expires is not None:
            presented = _instant(m['time'])
            if not isinstance(presented, datetime) or presented.tzinfo is None:
                fallo('el acuse del aviso requiere time con zona horaria')
                return
            if presented >= datetime.fromisoformat(expires):
                fallo('el cliente presentó un aviso caducado')
                return
        self._notifications[notification_id] = status

    def _on_notification_withdrawn(self, m, p, emisor, ref, fallo):
        self._notifications[p['notification_id']] = 'withdrawn'


    def _on_run_started(self, m, p, emisor, ref, fallo):
        madre_id, tc = p.get('parent_run_id'), p.get('tool_call_id')
        if madre_id is None:
            if p.get('input_id') not in self.inputs:
                fallo('input_id no corresponde a un input del cliente')
            raiz = self.active_root_run
            if raiz:
                fallo(f'abre una ejecución raíz con {raiz} todavía activa')
        else:
            madre = self.runs.get(madre_id)
            if madre is None or not madre.active:
                fallo('parent_run_id no es una ejecución activa')
            else:
                if madre.closing:
                    fallo('parent_run_id es una ejecución que se está cerrando')
                madre.children.add(m['id'])
            if tc is not None and (self.tool_run.get(tc) != madre_id or tc in self.ended_tools):
                fallo('tool_call_id no es una herramienta abierta de la ejecución madre')
        self.runs[m['id']] = RunInfo(m['id'], madre_id, tc)

    def _on_run_finished(self, m, p, emisor, ref, fallo):
        info = self.runs.get(p.get('run_id'))
        if info is None or not info.active:
            fallo('cierra una ejecución que no está abierta')
            return
        hijas = sorted(c for c in info.children if self.runs[c].active)
        if hijas:
            fallo(f'termina antes que sus subejecuciones {hijas}')
        if info.open_tools:
            fallo(f'termina con herramientas sin tool_end {sorted(info.open_tools)}')
        info.active, info.outcome = False, p.get('outcome')

    # -- mensajes (§4.3) ---------------------------------------------------
    def _on_message_start(self, m, p, emisor, ref, fallo):
        self.messages[m['id']] = p.get('run_id')

    def _on_message_delta(self, m, p, emisor, ref, fallo):
        if p.get('message_id') not in self.messages:
            fallo(f'{m.get("type")} sin message_start')
        elif p.get('message_id') in self.ended_messages:
            fallo(f'{m.get("type")} tras message_end')

    def _on_message_end(self, m, p, emisor, ref, fallo):
        self._on_message_delta(m, p, emisor, ref, fallo)
        self.ended_messages.add(p.get('message_id'))

    # -- herramientas (§4.4) -----------------------------------------------
    def _open_tool(self, tc, p):
        self.tools[tc], self.tool_run[tc] = p, p.get('run_id')
        if p.get('run_id') in self.runs:
            self.runs[p['run_id']].open_tools.add(tc)

    def _on_tool_start(self, m, p, emisor, ref, fallo):
        self._open_tool(m['id'], p)
        if p.get('side') == 'client' and p.get('name') not in self.client_tools:
            fallo(f'herramienta del cliente {p.get("name")} no declarada en client_tools')
        aid = p.get('approval_id')
        if aid is None:
            return
        a = self.approvals.get(aid)
        if a is None:
            fallo('approval_id no es una aprobación conocida')
        elif a.state != 'approved' or a.scope != 'session':
            fallo('approval_id no autoriza: no es una aprobación session vigente')
        elif a.request.get('name') != p.get('name') or a.request.get('digest') != digest(p.get('arguments', {})):
            fallo('approval_id no autoriza: otra herramienta u otros argumentos')

    def _on_tool_end(self, m, p, emisor, ref, fallo):
        tc = p.get('tool_call_id')
        inicio = self.tools.get(tc)
        if inicio is None:
            fallo('tool_end sin tool_start')
            return
        lado, estado = inicio.get('side'), p.get('status')
        if emisor == 'client' and ref != tc:
            fallo('el cliente debe responder con reply_to al tool_start')
        if tc in self.ended_tools:
            if emisor == 'client' and tc in self.cancelled_client_tools:
                return  # tardío o cruzado con el cancelled del agente: se ignora (§4.4)
            if emisor == 'agent' and lado == 'client' and estado == 'cancelled' and tc in self.client_ended_tools \
                    and tc not in self.cancelled_client_tools:
                self._cancel_client_tool(tc)  # se cruza con el del cliente: vale el cancelled
                return
            fallo('tool_end repetido')
            return
        if emisor != lado:
            if emisor == 'agent' and lado == 'client':
                if estado != 'cancelled':
                    fallo('el agente solo puede cerrar una herramienta del cliente con cancelled')
                self._cancel_client_tool(tc)
            else:
                fallo(f'lo cierra {emisor} y la herramienta es del lado {lado}')
        elif emisor == 'client':
            self.client_ended_tools.add(tc)
        pedidas = self.approvals_by_tool.get(tc)
        ultima = self.approvals[pedidas[-1]].state if pedidas else None
        if ultima == 'pending':
            fallo('cierra la herramienta con su aprobación pendiente; antes va approval_result cancelled')
        elif ultima == 'cancelled' and estado != 'cancelled':
            fallo('una herramienta con la aprobación cancelada se cierra con cancelled')
        if estado == 'success' and not self._approved(tc):
            fallo('herramienta ejecutada sin aprobación vigente')
        self.ended_tools.add(tc)
        if self.tool_run.get(tc) in self.runs:
            self.runs[self.tool_run[tc]].open_tools.discard(tc)

    def _cancel_client_tool(self, tc):
        self.cancelled_client_tools.add(tc)
        self._closing(self.tool_run.get(tc))

    def _closing(self, run_id):
        """La ejecución entra en cierre: ya no empieza trabajo nuevo (§4.2)."""
        if run_id in self.runs:
            self.runs[run_id].closing = True

    def _approved(self, tc) -> bool:
        """Sin approval_request no hay nada que comprobar; con ella, la última debe estar aprobada."""
        pedidas = self.approvals_by_tool.get(tc)
        return not pedidas or self.approvals[pedidas[-1]].state == 'approved'

    # -- aprobaciones (§4.5) -----------------------------------------------
    def _on_approval_request(self, m, p, emisor, ref, fallo):
        if p.get('digest') != digest(p.get('arguments', {})):
            fallo('el digest no corresponde a los argumentos')
        if 'expires' in p and not _before(m.get('time', ''), p.get('expires', '')):
            fallo('la petición nace caducada')
        tc = p.get('tool_call_id')
        inicio = self.tools.get(tc)
        if inicio is None or tc in self.ended_tools:
            fallo('approval_request de una herramienta que no está abierta')
        elif inicio.get('name') != p.get('name') or digest(inicio.get('arguments', {})) != p.get('digest'):
            fallo('approval_request no coincide con su tool_start')
        elif inicio.get('truncated'):
            fallo('approval_request de una llamada con truncated')
        self.approvals[m['id']] = ApprovalInfo(p)
        self.approvals_by_tool.setdefault(tc, []).append(m['id'])

    def _on_approval_result(self, m, p, emisor, ref, fallo):
        a = self.approvals.get(ref)
        if a is None:
            return  # reply_to ya se marcó; el agente contestaría unknown_approval
        decision, tc = p.get('decision'), a.request.get('tool_call_id')
        if a.state != 'pending':
            # Un sí del cliente que llega tras el expired o el cancelled del agente se ignora (§4.5).
            if a.state in ('expired', 'cancelled') and emisor == 'client':
                return
            # El cancelled del agente que se cruza con la respuesta del cliente vale más.
            if emisor == 'agent' and decision == 'cancelled' and a.state in ('approved', 'denied') \
                    and tc not in self.ended_tools:
                a.state, a.scope = 'cancelled', None
                self._closing(a.request.get('run_id'))
                return
            fallo('aprobación ya resuelta')
            return
        caducada = 'expires' in a.request and not _before(m.get('time', ''), a.request.get('expires', ''))
        if emisor == 'agent':
            if decision == 'cancelled':
                a.state = 'cancelled'
                self._closing(a.request.get('run_id'))
                return
            if 'expires' not in a.request:
                fallo('declara caducada una petición sin expires')
            elif not caducada:
                fallo('declara caducada una petición antes de expires')
            a.state = 'expired'
            return
        alcance = p.get('scope')
        if alcance and alcance not in a.request.get('scopes', []):
            fallo(f'alcance {alcance} no ofrecido')
            a.state = 'invalid'
        elif decision == 'approved' and caducada:
            a.state = 'expired'  # tarde: no cuenta como aprobación
        else:
            a.state, a.scope = decision, alcance

    # -- estado compartido (§7.2) ------------------------------------------
    def _on_state_delta(self, m, p, emisor, ref, fallo):
        for op in p.get('patch', []):
            ruta = str(op.get('path', '')) if isinstance(op, dict) else ''
            if ruta != '/' + str(emisor) and not ruta.startswith(f'/{emisor}/'):
                fallo(f'{emisor} modifica una raíz ajena ({ruta})')
            desde = op.get('from') if isinstance(op, dict) else None
            if op.get('op') == 'move' and desde and not str(desde).startswith(f'/{emisor}'):
                fallo(f'{emisor} modifica una raíz ajena ({desde})')

    def _on_state_snapshot(self, m, p, emisor, ref, fallo):
        for raiz in p:
            if raiz != emisor:
                fallo(f'{emisor} modifica una raíz ajena (/{raiz})')

    # -- reanudación (§6) --------------------------------------------------
    def _on_snapshot(self, m, p, emisor, ref, fallo):
        if self._resume_hello is None or ref != self._resume_hello:
            fallo('snapshot fuera de una reanudación')
        self._needs_snapshot = False
        estados = {r.get('run_id'): r for r in p.get('runs', []) if isinstance(r, dict)}
        for rid in self.active_runs:
            if rid not in estados:
                fallo(f'el snapshot omite la ejecución activa {rid}')
        for rid, r in estados.items():
            info = self.runs.get(rid)
            if r.get('status') == 'active':
                if info is not None and not info.active:
                    fallo(f'relanza la ejecución terminada {rid}')
                elif info is None:
                    self.runs[rid] = RunInfo(rid, r.get('parent_run_id'))
            elif info is not None and info.active:
                info.active, info.outcome = False, r.get('outcome')
                info.open_tools.clear()
        for previo in p.get('last_messages', []) + p.get('pending_approvals', []):
            if isinstance(previo, dict):
                self._absorb(previo, fallo)
        for pedida in p.get('pending_approvals', []):
            if isinstance(pedida, dict) and pedida.get('type') != 'approval_request':
                fallo('pending_approvals solo lleva approval_request')

    def _absorb(self, previo, fallo):
        """Incorpora un mensaje que el cliente se perdió y llega dentro de snapshot."""
        mid, t = previo.get('id'), previo.get('type')
        if mid in self.seen:
            return
        self.seen[mid] = previo
        p = previo.get('payload') if isinstance(previo.get('payload'), dict) else {}
        if t == 'tool_start':
            self._open_tool(mid, p)
        elif t == 'tool_end':
            tc = p.get('tool_call_id')
            self.ended_tools.add(tc)
            if self.tool_run.get(tc) in self.runs:
                self.runs[self.tool_run[tc]].open_tools.discard(tc)
        elif t == 'message_start':
            self.messages[mid] = p.get('run_id')
        elif t == 'message_end':
            self.ended_messages.add(p.get('message_id'))
        elif t == 'approval_request':
            if p.get('digest') != digest(p.get('arguments', {})):
                fallo('el digest no corresponde a los argumentos')
            tc = p.get('tool_call_id')
            if tc not in self.tools and p.get('run_id') in self.runs:
                self._open_tool(tc, {'run_id': p.get('run_id'), 'name': p.get('name'),
                                     'arguments': p.get('arguments', {}), 'side': 'agent'})
            self.approvals[mid] = ApprovalInfo(p)
            self.approvals_by_tool.setdefault(tc, []).append(mid)

    # -- cierre (§4.8) -----------------------------------------------------
    def _on_close(self, m, p, emisor, ref, fallo):
        self.closed.add(emisor)
